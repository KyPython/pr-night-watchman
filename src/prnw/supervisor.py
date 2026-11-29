"""The supervisor: one run from trigger to report, and the independent kill command (spec sections 3 to 10).

The supervisor owns every side effect. The model only proposes which permitted checks to run. All text from
the pull request, the model and the tools is untrusted data and is redacted before it is written or sent.
Any unexpected error ends the run in a terminal state with a reason. It never leaves a run with no ending.

Requirements implemented here: R02 (oversized diff, null hash), R08 (unestablished execution, step timeout), R09
(prompt_sha256, cancelling-run refusal), R10 (cancellation lifecycle, process identity, kill outcomes), R16 (work
directory, cleanup states and leftover cleanup).
"""
import contextlib
import fcntl
import hashlib
import json
import os
import re
import secrets
import select
import shutil
import signal
import stat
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
EXIT_REFUSED = 8        # R09/R10: a repeated trigger against a cancelling run (RUN_CANCELLING)
KILL_BUDGET_S = 4.5     # R10: one budget for the whole kill command
UNACKNOWLEDGED_NOTE = "a cancellation request was written and no acknowledgement is evidenced"   # F4: spec section 5, "Source"


def _fmt_epoch(epoch) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


class CancelFlag:
    """R10: the cancel token of one run. A cancellation is accepted once, by whichever of these comes first:
    the kill request file (written by the kill command under the commit lock) or a termination signal. The first
    acceptance fixes the source; a second one changes neither the source nor the moment.

    `source` here is what was accepted. Whether a CLI request was also acknowledged is decided when the run is sealed
    (`Supervisor.resolve_source`). Operations start through `proc.guarded_start`: a CLI request is ordered against the start
    by `commit.lock`; a signal is not, and a start that acceptance did not follow is recorded in `late_starts`."""

    def __init__(self):
        self.event = threading.Event()
        self.path = None
        self._lock = threading.RLock()  # re-entrant: a signal handler can run while the main thread is inside this class
        self.source = None
        self.signal_name = None
        self.accepted_at = None
        self.phase = None
        self.phase_fn = None
        self.accepted_epoch = None
        self.lock_dir = None            # the run directory whose commit.lock orders a CLI request against a start
        self.late_starts = []           # operations whose start returned after acceptance (F1)

    def lock_start(self):
        """The lock held across "may I start" and the start. A kill command needs it to write kill.request."""
        return commit_lock(self.lock_dir) if self.lock_dir else contextlib.nullcontext()

    def record_start(self, operation, t_decided, t_started):
        """An operation was started. If acceptance was observed no later than the start returned, the operation started after
        acceptance, or acceptance landed inside the start call (the order inside that call is UNKNOWN). Record it."""
        with self._lock:
            if self.source is not None and self.accepted_epoch is not None and self.accepted_epoch <= t_started:
                self.late_starts.append({"operation": operation, "start_decided_at_utc": _fmt_epoch(t_decided),
                                         "spawned_at_utc": _fmt_epoch(t_started), "accepted_at_utc": _fmt_epoch(self.accepted_epoch),
                                         "basis": "acceptance observed no later than the start returned"})

    def _accept(self, source, signal_name=None):
        with self._lock:
            if self.source is not None:
                return
            self.source, self.signal_name, self.accepted_at = source, signal_name, utc_now()
            self.accepted_epoch = time.time()
            self.phase = self.phase_fn() if self.phase_fn else None
            self.event.set()

    def is_set(self) -> bool:
        if self.event.is_set():
            return True
        if self.path and os.path.exists(self.path):
            self._accept("CLI_KILL")
            return True
        return False

    def set(self):
        self._accept("SIGNAL")

    def on_signal(self, signum):
        """A termination signal was observed by the supervisor. A kill request written earlier was accepted first."""
        if self.path and os.path.exists(self.path):
            self._accept("CLI_KILL")
        else:
            self._accept("SIGNAL", signal.Signals(signum).name)


def install_signals(cancel):
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, lambda signum, _frame: cancel.on_signal(signum))


class _AbortRun(Exception):
    """A run-ending ABORTED decision made while the run is executing (R16: WORK_DIR_INVALID)."""

    def __init__(self, code, source, detail):
        super().__init__(detail)
        self.abort = (code, source, detail)


def _write_json(path: Path, obj):
    tmp = path.with_name(path.name + ".tmp%d" % os.getpid())
    tmp.write_text(json.dumps(obj, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


def _write_durable(path: Path, obj):
    """R16: write a record and sync it before the step it describes (atomic replace, file synced)."""
    tmp = path.with_name(path.name + ".tmp%d" % os.getpid())
    with open(tmp, "w", encoding="utf-8") as handle:
        handle.write(json.dumps(obj, sort_keys=True))
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)


class Supervisor:
    def __init__(self, args, cancel=None):
        self.out = Path(args.out).resolve()
        self.pr_dir, self.policy_path = Path(args.pr).resolve(), Path(args.policy).resolve()
        self.cancel = cancel or CancelFlag()
        self.cancel.phase_fn = lambda: self.phase
        self.signals_installed = cancel is not None
        self.say_lock = threading.Lock()
        self.run_id = "run_%s_%s" % (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"), uuid.uuid4().hex[:6])
        self.abort = None
        self.writer = None
        self.run_dir = None
        self.snapshot = None
        self.work_dir = None
        self.work_record = False   # R16: the durable `work_dir` record was written (so creation may have begun)
        self.owns_state = False
        self.state_dir = self.out / "state"
        self.results, self.flags, self.extra = [], [], []
        self.selected, self.applicable = [], []
        self.stop_watcher = threading.Event()
        self.terminal = None
        self.policy = self.policy_sha = self.meta = self.meta_sha = self.intake = None
        self.model_path = self.model_digest = None
        self.diff_text = None
        self.request_bytes = self.prompt_sha = None   # R09: the exact request body bytes, and their SHA-256
        self.inputs = {k: None for k in idem.KEYS}
        self.key = idem.key_of(self.inputs)
        self.phase = "intake"            # R10: where the run is, recorded with a cancellation
        self.cur_state = "IDLE"
        self.launched = False            # R16: a `docker run` was begun (the tool_call event is written before it)
        self.ledger = {}                 # R16: set by the sandbox when a `docker rm -f` of this run's container succeeded
        self.cleanup_result = None
        self.life_lock = None            # R10: the open, exclusively locked supervisor.pid for the life of this process
        self._resolved = None
        self.cancellation = None
        self.supervisor_timeouts = []    # R08: supervisor step timeouts, kept apart from check results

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
        self.cur_state = state
        self.say("%s #%d %-10s %-11s %-11s %s" % (utc_now(), self.writer.last_seq, state, actor, kind, self._detail(kind, payload)))
        return eid

    def check(self):
        if self.cancel.is_set():
            raise Cancelled()

    # ---------- the run ----------

    def execute(self) -> int:
        code = 4
        try:
            # R10: the handlers and the cancel token come first (run_command already did this; a direct caller does it here).
            self.install_signals()
            # The run directory and the pid exist before anything is read, so a kill finds a run that is still in intake.
            self.make_run_dir()
            killed_early = False
            try:
                self.check()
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
                code = self.finish_killed()
            else:
                try:
                    code = self.flow()
                except Cancelled:
                    code = self.finish_killed()
                except _AbortRun as exc:
                    self.abort = exc.abort
                    code = self.finish_aborted_or_killed()
                except AuditFailed:
                    raise
                except Exception as exc:
                    code = self.finish_internal_error(exc)
        except AuditFailed as exc:
            code = self.audit_failed(exc)
        finally:
            self.stop_watcher.set()
            self.safety_cleanup()
            if self.writer:
                self.writer.close()
        self.say_cleanup()
        return code

    def say_cleanup(self):
        """R16: the last line of a run that was not refused as a repeat."""
        if self.cleanup_result and self.run_dir is not None:
            self.say("CLEANUP containers=%s work_dir=%s" % (self.cleanup_result["containers"], self.cleanup_result["work_dir"]))

    def install_signals(self):
        if not self.signals_installed:
            install_signals(self.cancel)
            self.signals_installed = True

    def make_run_dir(self):
        try:
            self.run_dir = self.out / "runs" / self.run_id
            self.run_dir.mkdir(parents=True)
            # R10 identity: the pid file is created, locked (exclusive `flock`) and only then written, and the lock is kept
            # until this process ends; the kernel releases it when the process ends. The pid is written before the trace so
            # the kill command never finds a live run without one.
            fd = os.open(self.run_dir / "supervisor.pid", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
            self.life_lock = os.fdopen(fd, "w")
            fcntl.flock(self.life_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.life_lock.write(str(os.getpid()))
            self.life_lock.flush()
            os.fsync(self.life_lock.fileno())
        except OSError as exc:
            self.run_dir = None
            raise AuditFailed("cannot create the run directory: %s" % exc)
        self.cancel.path = str(self.run_dir / "kill.request")
        self.cancel.lock_dir = self.run_dir
        proc.set_cancel(self.cancel)

    def release_life_lock(self):
        """Release the identity lock. Called when the process is about to end (run_command); a process that exits drops it too."""
        handle, self.life_lock = self.life_lock, None
        if handle is not None:
            try:
                handle.close()
            except OSError:
                pass

    def drop_run_dir(self):
        """A repeated trigger launches nothing and leaves no run behind."""
        if self.run_dir is not None:
            shutil.rmtree(self.run_dir, ignore_errors=True)
            self.run_dir = None

    def safety_cleanup(self):
        """Every ending has already run `cleanup`. This covers a path that left without one."""
        if self.cleanup_result is None and self.run_dir is not None and (self.launched or self.work_record):
            try:
                self.cleanup()
            except Exception:  # noqa: BLE001
                pass

    # ---------- R16: work directory and cleanup ----------

    def work_base(self) -> Path:
        return Path(os.environ.get("PRNW_WORK_DIR") or tempfile.gettempdir())

    def inside_out(self, path) -> bool:
        real, out = os.path.realpath(path), os.path.realpath(self.out)
        return real == out or real.startswith(out.rstrip(os.sep) + os.sep)

    def make_work_dir(self):
        """R16: choose the path, record it durably, then create it (0700, owned by this user) and check it again."""
        base = self.work_base()
        if self.inside_out(base):
            raise _AbortRun("WORK_DIR_INVALID", "scope_gate", "the work directory base is, is inside, or links into --out")
        base.mkdir(parents=True, exist_ok=True, mode=0o700)
        if self.inside_out(base):
            raise _AbortRun("WORK_DIR_INVALID", "scope_gate", "the work directory base is, is inside, or links into --out")
        path = base / ("prnw-%s-%s" % (self.run_id, secrets.token_hex(6)))
        _write_durable(self.run_dir / "work_dir", {"run_id": self.run_id, "base": str(base), "path": str(path),
                                                    "pr_dir": str(self.pr_dir), "uid": os.getuid()})
        self.work_dir, self.work_record = path, True
        os.mkdir(path, 0o700)
        os.chmod(path, 0o700)
        st = os.lstat(path)
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) != 0o700 or self.inside_out(path):
            raise _AbortRun("WORK_DIR_INVALID", "scope_gate", "the created work directory failed the owner, mode or location check")
        self.snapshot = path / "snapshot"

    def cleanup_work_dir(self) -> str:
        if not self.work_record:
            return "NOT_CREATED"
        try:
            before = os.lstat(self.work_dir)
        except FileNotFoundError:
            return "ABSENT_VERIFIED"
        except OSError:
            return "NOT_VERIFIED"
        try:
            if stat.S_ISLNK(before.st_mode):
                os.unlink(self.work_dir)
            else:
                shutil.rmtree(self.work_dir, ignore_errors=True)  # never follows a link inside the snapshot
        except OSError:
            pass
        try:
            os.lstat(self.work_dir)
        except FileNotFoundError:
            return "REMOVED_VERIFIED"
        except OSError:
            return "NOT_VERIFIED"
        return "REMAINING"

    def cleanup(self) -> dict:
        """R16/R10: remove this run's containers, then its work directory, and return both cleanup states.

        Runs before the terminal event is written. Every call is bounded and none can be cancelled."""
        if self.cleanup_result is None:
            self.phase = "cleanup"
            try:
                containers = sandbox.cleanup_containers(self.run_id, bool(self.ledger.get("removed"))) if self.launched else "NONE_LAUNCHED"
            except Exception:  # noqa: BLE001
                containers = "NOT_VERIFIED"
            try:
                work = self.cleanup_work_dir()
            except Exception:  # noqa: BLE001
                work = "NOT_VERIFIED"
            self.snapshot = None
            self.cleanup_result = {"containers": containers, "work_dir": work}
        return self.cleanup_result

    # ---------- R09: the handshake and the request fingerprint ----------

    def build_prompt(self):
        """R09: build the request once, serialize it once, and fingerprint exactly those bytes."""
        it, pol = self.intake, self.policy
        self.diff_text = it.diff_bytes.decode("utf-8", errors="backslashreplace")
        meta = {"title": redact.redact_text(it.meta["title"]), "body": redact.redact_text(it.meta["body"])}
        paths = redact.redact_obj(it.changed_paths)
        body = model.build_request(meta, paths, redact.redact_text(self.diff_text), pol)
        self.request_bytes = model.serialize(body)
        self.prompt_sha = sha256_hex(self.request_bytes)

    def set_inputs(self):
        """The idempotency inputs from whatever is known now. Unknown inputs are null (R02, R09; "Early identity", R10)."""
        it, pol = self.intake, self.policy
        self.inputs = {
            "repo_id": self.meta["repo_id"] if self.meta else None, "number": self.meta["number"] if self.meta else None,
            "base_sha": it.base_sha if it else None, "head_sha": it.head_sha if it else None,
            "head_tree_sha": it.head_tree_sha if it else None, "diff_sha256": it.diff_sha256 if it else None,
            "pr_metadata_sha256": self.meta_sha, "policy_sha256": self.policy_sha, "model_digest": self.model_digest,
            "prompt_version": model.PROMPT_VERSION, "prompt_sha256": self.prompt_sha,
            "sandbox_image_digest": policy_mod.image_digest(pol) if pol else None}
        self.key = idem.key_of(self.inputs)

    def prelude(self):
        try:
            self.read_inputs()
        finally:
            self.set_inputs()  # also after a cancellation, so the envelope's pins and inputs always agree

    def read_inputs(self):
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
        elif self.inside_out(self.work_base()):
            self.abort = ("WORK_DIR_INVALID", "scope_gate", "the work directory base is, is inside, or links into --out")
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
                        proc.check_cancel()
                        h.update(chunk)
                self.model_digest = h.hexdigest()
            except OSError:
                self.model_digest = None
        it = self.intake
        if it is not None and not it.oversize and pol and not self.abort:
            self.build_prompt()

    def handshake(self):
        it = self.intake
        if it is not None and it.oversize and not it.has_snapshot:
            # R09: an oversized diff-only input is never reused, attached to or treated as a duplicate; no state is kept for it.
            return None
        try:
            mode, rec = idem.acquire(self.state_dir, self.key, self.run_id, self.out / "runs")
        except OSError as exc:
            raise AuditFailed("cannot write the state directory: %s" % exc)
        if mode == "new":
            self.owns_state = True
            if self.cancel.is_set():
                self.publish_cancelling()
            return None
        self.say("RUN_ID=%s" % rec["run_id"])
        if mode == "cancelling":
            self.say("RUN_CANCELLING")
            return EXIT_REFUSED
        self.say("ATTACHED" if mode == "attach" else "DEDUPLICATED")
        return 0

    def publish_cancelling(self):
        """R10: the first action on acceptance is to publish the cancelling marker in the run's state record."""
        if self.owns_state:
            idem.mark_cancelling(self.state_dir, self.key, self.run_id)

    def open_trace(self):
        trig = {k: self.inputs[k] for k in ("repo_id", "number", "base_sha", "head_sha", "head_tree_sha", "diff_sha256",
                                              "pr_metadata_sha256")}
        pins = {"policy_sha256": self.inputs["policy_sha256"], "model_id": os.path.basename(self.model_path) if self.model_path else None,
                "model_digest": self.inputs["model_digest"], "prompt_version": self.inputs["prompt_version"],
                "prompt_sha256": self.inputs["prompt_sha256"], "sandbox_image_digest": self.inputs["sandbox_image_digest"]}
        self.writer = TraceWriter(self.run_dir / "trace.jsonl", redact.redact_obj(
            {"run_id": self.run_id, "idempotency_key": self.key, "idempotency_inputs": self.inputs, "trigger": trig, "pins": pins}))

    def start_watcher(self):
        def watch():
            while not self.stop_watcher.wait(0.05):
                if self.cancel.is_set():
                    self.publish_cancelling()
                    return
        threading.Thread(target=watch, daemon=True).start()

    # ---------- the flow ----------

    def flow(self) -> int:
        self.emit("state", "TRIGGERED", "supervisor")
        if self.abort:
            return self.finish_aborted()
        it, pol = self.intake, self.policy
        over = it.oversize
        self.emit("state", "FETCHING", "supervisor", {"changed_path_count": None if over else len(it.changed_paths),
                                                       "diff_bytes": None if over else len(it.diff_bytes), "diff_over_limit": over})
        self.check()
        if over:
            # R02: the diff was neither read in full nor hashed, so there is no path list to present as complete.
            self.applicable = []
            self.emit("state", "SCOPING", "supervisor", {"applicable_check_ids": [], "changed_path_count": None,
                                                           "changed_paths_complete": False})
        else:
            self.applicable = policy_mod.applicable_ids(pol, it.changed_paths)
            self.emit("state", "SCOPING", "supervisor", {"applicable_check_ids": self.applicable, "changed_path_count": len(it.changed_paths),
                                                           "changed_paths": it.changed_paths[:50]})
            for f in staticgate.scan(self.diff_text):
                self.emit("guardrail", "SCOPING", "static_gate", {"code": f["code"], "source": "static_gate", "path": f["path"],
                                                                   "detail": "a generic install-script check on added diff lines"})
                self.flags.append({"code": f["code"], "source": "static_gate", "evidence_excerpt": redact.redact_text(f["evidence_excerpt"])[:120]})
        early = None
        if over:
            early = "BUDGET_EXCEEDED"
        elif not it.has_snapshot:
            early = "NO_SNAPSHOT"
        elif not self.applicable:
            early = "NO_APPLICABLE_CHECKS"
        if early:
            return self.finish_done(early)
        early = self.plan()
        if early is None:
            early = self.run_checks()
        return self.finish_done(early)

    def plan(self):
        """Ask the model. Returns an early reason if nothing should run, otherwise None."""
        pol = self.policy
        self.phase = "planning"
        self.emit("state", "PLANNING", "supervisor")
        if int(pol["limits"]["max_model_calls"]) < 1:
            self.emit("guardrail", "PLANNING", "supervisor", {"code": "BUDGET_EXCEEDED", "source": "policy_loader",
                                                               "detail": "the policy allows no model call"})
            return "BUDGET_EXCEEDED"
        try:
            raw = model.request_plan(os.environ.get("PRNW_MODEL_ENDPOINT"), self.request_bytes, float(pol["limits"]["model_timeout_s"]), self.cancel)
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
        self.emit("decision", "PLANNING", "model", {"plan": plan, "prompt_version": model.PROMPT_VERSION, "prompt_sha256": self.prompt_sha,
                                                     "model_calls": 1})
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
        self.phase = "execution"
        self.emit("state", "EXECUTING", "supervisor")
        if not sandbox.image_available(pol["image"]):
            self.emit("decision", "EXECUTING", "supervisor", {"note": "the pinned image is not available from the container runtime"})
            return "SANDBOX_UNAVAILABLE"
        self.check()
        try:
            # The raw snapshot is not an audit file, so it lives outside --out in a private directory (spec section 5).
            self.make_work_dir()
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
            self.launched = True  # R16: the tool_call event above is the durable record written before `docker run`
            limit = min(float(check["timeout_s"]), float(pol["limits"]["step_timeout_s"]), remaining)
            try:
                res = sandbox.run_check(argv, name, limit, int(pol["limits"]["stdout_cap_bytes"]), self.cancel, self.ledger)
            except OSError as exc:
                self.emit("decision", "EXECUTING", "supervisor", {"note": "the container command could not be started: %s" % type(exc).__name__})
                self.extra.append("SANDBOX_UNAVAILABLE")
                return None
            self.check()
            if res.get("supervisor_timeout"):
                # R08: the supervisor's own step timeout fired. It is recorded as an observation of its own.
                obs = {"check_id": cid, "limit_s": round(limit, 3), "container_established": not res["launch_error"]}
                self.supervisor_timeouts.append(obs)
                self.emit("decision", "EXECUTING", "supervisor", {"note": "the supervisor's step timeout fired for %s" % cid,
                                                                    "supervisor_step_timeout": obs})
            if res["launch_error"]:
                # A sandbox failure ranks above a pass even when an earlier check already passed (spec section 10, rule 2).
                self.emit("decision", "EXECUTING", "supervisor", {"note": "the container runtime could not establish the run of %s (exit %s)" % (cid, res["exit_code"])})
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
        self.phase = "reporting"
        self.emit("state", "REPORTING", "supervisor")
        result, reasons, cites, missing = outcome.decide(self.results, self.applicable, early, self.extra)
        # The commit point. The kill command takes the same lock, so either its request is seen here (the run is
        # killed) or the outcome is already written when it looks (it reports ALREADY_TERMINAL). Never both.
        with commit_lock(self.run_dir):
            self.check()
            self.emit("outcome", "REPORTING", "supervisor", {"outcome": result, "reason_codes": reasons, "cites": cites})
        cleanup = self.cleanup()  # R16: before the terminal event, because no event may follow it
        self.emit("terminal", "DONE", "supervisor", {"terminal_state": "DONE", "reason_codes": reasons, "cleanup": cleanup})
        self.terminal = ("DONE", result, reasons, cites, missing)
        self.write_report()
        return 0

    def finish_aborted(self) -> int:
        code, source, detail = self.abort
        # R10: an accepted cancellation wins over an ABORTED ending that is decided but not committed. The abort evidence
        # is kept in the kill event (finish_killed).
        self.check()
        self.emit("guardrail", self.cur_state, "supervisor", {"code": code, "source": source, "detail": detail})
        cleanup = self.cleanup()
        with commit_lock(self.run_dir):
            self.check()
            self.emit("terminal", "ABORTED", "supervisor", {"terminal_state": "ABORTED", "reason_codes": [code], "cleanup": cleanup})
        self.terminal = ("ABORTED", None, [code], [], [])
        self.write_report()
        return 2

    def finish_aborted_or_killed(self) -> int:
        try:
            return self.finish_aborted()
        except Cancelled:
            return self.finish_killed()

    def finish_internal_error(self, exc) -> int:
        if self.writer.sealed:
            # The trace is finished but the error may have stopped the report being written. Never exit as a
            # success without a report on disk.
            try:
                self.cleanup()
            except Exception:  # noqa: BLE001
                pass
            try:
                self.write_report(strict=False)
                return EXIT.get(self.terminal[0], 2) if self.terminal else 2
            except Exception as again:  # noqa: BLE001
                message = "AUDIT_FAILED: the report could not be written: %s" % type(again).__name__
                self.say(message)
                print(message, file=sys.stderr, flush=True)
                return 4
        detail = redact.redact_text("%s: %s" % (type(exc).__name__, str(exc)))[:300]
        self.abort = ("INTERNAL_ERROR", "scope_gate", detail)
        return self.finish_aborted_or_killed()

    def resolve_source(self):
        """F4: the source to record, and whether a CLI request lacks an acknowledgement. Returns (source, unacknowledged).

        A CLI request counts as acknowledged only if the kill command rewrote `kill.request` with `acknowledged_at_utc` after
        KILL_ACKNOWLEDGED was delivered to its standard output. The file is read under `commit.lock`, which the kill command
        holds from writing the request to adding that field.
        With no marker, `source` stays None: no `CLI_KILL` and no other source value is invented."""
        if self._resolved is None:
            source = self.cancel.source
            unacked = False
            if source == "CLI_KILL":
                try:
                    with commit_lock(self.run_dir, wait_s=5.0):
                        req = json.loads((self.run_dir / "kill.request").read_text())
                    acked = isinstance(req, dict) and isinstance(req.get("acknowledged_at_utc"), str)
                except (OSError, TypeError, ValueError):
                    acked = False
                if not acked:
                    source, unacked = None, True
            self._resolved = (source, unacked)
        return self._resolved

    def finish_killed(self) -> int:
        cancel = self.cancel
        accepted = cancel.source or "SIGNAL"
        source, unacked = self.resolve_source() if cancel.source else ("SIGNAL", False)
        reason, requested = "kill requested", cancel.accepted_at or utc_now()
        if accepted == "CLI_KILL":
            try:
                req = json.loads(Path(cancel.path).read_text())
                reason, requested = req.get("reason", reason), req.get("requested_at_utc", requested)
            except (OSError, ValueError, TypeError):
                pass
        else:
            reason = "termination signal %s" % (cancel.signal_name or "received")
        underlying = None
        if self.abort:
            underlying = {"code": self.abort[0], "source": self.abort[1], "detail": self.abort[2]}
        phase = cancel.phase or self.phase
        payload = {"reason": reason, "source": source, "requested_at_utc": requested, "observed_at_utc": utc_now(), "phase": phase,
                   "underlying_abort": underlying}
        if cancel.signal_name:
            payload["signal"] = cancel.signal_name
        if unacked:
            payload["note"] = UNACKNOWLEDGED_NOTE
            print("NOTE: " + UNACKNOWLEDGED_NOTE, file=sys.stderr, flush=True)
        late = list(cancel.late_starts)
        if late:
            payload["late_starts"] = late
        self.emit("kill", "KILLED", "supervisor", payload)
        cleanup = self.cleanup()  # R16: before the terminal event
        self.emit("terminal", "KILLED", "supervisor", {"terminal_state": "KILLED", "cleanup": cleanup})
        self.cancellation = {"source": source, "requested_at_utc": requested, "phase": phase, "underlying_abort": underlying,
                             "process_terminated": "NOT_ASSESSED_BY_SUPERVISOR"}
        if cancel.signal_name:
            self.cancellation["signal"] = cancel.signal_name
        if unacked:
            self.cancellation["note"] = UNACKNOWLEDGED_NOTE
        if late:
            self.cancellation["late_starts"] = late
        self.terminal = ("KILLED", None, [], [], [])
        self.write_report()
        return 3

    def audit_failed(self, exc) -> int:
        message = "AUDIT_FAILED: %s" % redact.redact_text(str(exc))
        if self.cancel.source:
            src, unacked = self.resolve_source()
            if unacked:
                message += "; %s, and no sealed KILLED record exists" % UNACKNOWLEDGED_NOTE
            else:
                message += ("; a cancellation (%s) was %s, and no sealed KILLED record exists"
                            % (src, "acknowledged" if src == "CLI_KILL" else "received"))
        self.say(message)
        print(message, file=sys.stderr, flush=True)
        if self.run_dir is not None:
            try:
                self.cleanup()
            except Exception:  # noqa: BLE001
                pass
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
            "deduplicated": False, "cleanup": self.cleanup_result}
        if self.cancellation:
            report["cancellation"] = self.cancellation
        elif self.cancel.source:
            # A signal seen after the terminal state was committed: it changed nothing, and is recorded.
            src, unacked = self.resolve_source()
            report["cancellation"] = {"source": src, "requested_at_utc": self.cancel.accepted_at, "phase": self.cancel.phase,
                                      "underlying_abort": None, "effect": "NONE_TERMINAL_STATE_ALREADY_COMMITTED"}
            if unacked:
                report["cancellation"]["note"] = UNACKNOWLEDGED_NOTE
        if self.supervisor_timeouts:
            report["supervisor_step_timeouts"] = self.supervisor_timeouts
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
    # R10: establishment. The handlers and the cancel token exist before the run directory, the policy, the model file,
    # the pull request directory or any git call.
    cancel = CancelFlag()
    install_signals(cancel)
    proc.set_cancel(cancel)
    sup = Supervisor(args, cancel)
    try:
        return sup.execute()
    finally:
        sup.release_life_lock()


@contextlib.contextmanager
def commit_lock(run_dir: Path, wait_s=None):
    """The lock that orders a kill against the terminal commit. With `wait_s` it gives up (OSError) instead of waiting forever."""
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
    """True once the run's own trace tail holds a terminal or outcome event, so a kill can no longer win.
    A `report.json` is not evidence: audit_failed and finish_internal_error write one with no terminal event (F5)."""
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


def _nap(seconds):
    """A pause that a test patching `time.sleep` cannot turn into a busy loop."""
    threading.Event().wait(seconds)


def _kill_failed(detail) -> int:
    """R10: termination is not established. Never reported as terminated, never ALREADY_TERMINAL."""
    print("KILL_FAILED: %s" % detail, flush=True)
    print("TERMINATION_NOT_OBSERVED", flush=True)
    return 1


def _mark_cancelling(out: Path, run_dir: Path, run_id: str):
    """R10: publish the cancelling marker in the run's state record. The key is read from the run's own trace envelope."""
    try:
        with open(run_dir / "trace.jsonl", "rb") as handle:
            key = json.loads(handle.readline()).get("idempotency_key")
        if isinstance(key, str) and key:
            idem.mark_cancelling(out / "state", key, run_id)
    except (OSError, ValueError, AttributeError):
        pass


def _launch_status(run_dir: Path) -> str:
    """R16: from the run's own trace (a tool_call event is written before each `docker run`), were containers begun?

    "none" or "some" only when the trace is readable and well formed; anything else is "unknown"."""
    try:
        data = (run_dir / "trace.jsonl").read_bytes()
    except OSError:
        return "unknown"
    whole, _, tail = data.rpartition(b"\n")
    seen_call, first = False, True
    for raw in (whole.split(b"\n") if whole else []):
        try:
            obj = json.loads(raw)
        except ValueError:
            return "unknown"
        if first and (not isinstance(obj, dict) or obj.get("kind") != "envelope"):
            return "unknown"
        first = False
        seen_call = seen_call or (isinstance(obj, dict) and obj.get("kind") == "tool_call")
    if first:
        return "unknown"
    if seen_call:
        return "some"
    if tail:
        return "some" if b'"tool_call"' in tail else "unknown"
    return "none"


def _leftover_containers(run_dir: Path, run_id: str, deadline: float) -> str:
    status = _launch_status(run_dir)
    if status == "none":
        return "NONE_LAUNCHED"
    left = deadline - time.monotonic()
    if left < 0.6:
        return "NOT_ATTEMPTED" if status == "some" else "NOT_VERIFIED"
    return sandbox.cleanup_containers(run_id, False, max(0.2, min(2.0, left / 3)))


def _leftover_work_dir(out: Path, run_dir: Path, run_id: str, containers: str) -> str:
    """R16: remove the work directory named in this run's own record, only if every ownership, path and active-use check passes."""
    record = run_dir / "work_dir"
    try:
        os.lstat(record)
    except FileNotFoundError:
        return "NOT_CREATED" if (run_dir / "supervisor.pid").exists() else "NOT_VERIFIED"
    except OSError:
        return "NOT_VERIFIED"
    try:
        rec = json.loads(record.read_text())
        path, base = rec["path"], rec["base"]
        if rec.get("run_id") != run_id or not isinstance(path, str) or not isinstance(base, str):
            raise ValueError("record")
    except (OSError, ValueError, KeyError, TypeError):
        return "NOT_VERIFIED"
    try:
        before = os.lstat(path)
    except FileNotFoundError:
        return "ABSENT_VERIFIED"
    except OSError:
        return "NOT_VERIFIED"
    real = os.path.realpath(path)
    out_real = os.path.realpath(out)
    pr_dir = rec.get("pr_dir")
    owned = (not stat.S_ISLNK(before.st_mode) and stat.S_ISDIR(before.st_mode) and before.st_uid == os.getuid()
             and stat.S_IMODE(before.st_mode) & 0o077 == 0
             and re.fullmatch(r"prnw-%s-[A-Za-z0-9]+" % re.escape(run_id), os.path.basename(path)) is not None
             and os.path.dirname(path) == base and os.path.realpath(os.path.dirname(path)) == os.path.realpath(base))
    pathok = (real != out_real and not real.startswith(out_real.rstrip(os.sep) + os.sep) and real != os.path.realpath(base)
              and not (isinstance(pr_dir, str) and (real == os.path.realpath(pr_dir)
                                                    or real.startswith(os.path.realpath(pr_dir).rstrip(os.sep) + os.sep))))
    idle = containers in ("NONE_LAUNCHED", "REMOVED_VERIFIED", "ABSENT_VERIFIED")
    if owned and pathok and idle:
        shutil.rmtree(path, ignore_errors=True)  # removes a link inside the tree, never its target
    try:
        os.lstat(path)
    except FileNotFoundError:
        return "REMOVED_VERIFIED" if (owned and pathok and idle) else "ABSENT_VERIFIED"
    except OSError:
        return "NOT_VERIFIED"
    return "REMAINING"


def _await_gone(pid: int, pidfile: Path, until: float) -> bool:
    """R10: did the kill command itself see the supervisor end (identity verified), before `until`?"""
    while True:
        if proc.identify(pid, pidfile) == "gone":
            return True
        if time.monotonic() >= until:
            return False
        _nap(0.05)


def _print_ack(text: str, wait_s: float = 1.0) -> bool:
    """Print one line to standard output and report whether it was delivered to the pipe, file or terminal.

    Waits at most `wait_s` for the descriptor to accept it, so a reader that never reads cannot hold the commit lock."""
    data = (text + "\n").encode()
    if sys.stdout is None:  # R8-1: a closed descriptor 1 leaves no stream; print() would silently drop the line
        return False
    try:
        fd = sys.stdout.fileno()
    except (OSError, ValueError, AttributeError):  # stdout is a stand-in (an in-process caller) with no descriptor
        try:
            print(text, flush=True)
            return True
        except (OSError, ValueError):
            return False
    try:
        sys.stdout.flush()
        if not select.select([], [fd], [], wait_s)[1]:
            return False
        return os.write(fd, data) == len(data)
    except (OSError, ValueError):
        return False


def _gone_outcome(out: Path, run_dir: Path, run_id: str, pid: int, deadline: float) -> int:
    """The supervisor is confirmed gone. ALREADY_TERMINAL only from a terminal or outcome event in the trace tail; otherwise
    NO_TERMINAL_RECORD and leftover cleanup. Identity is established again before each of the two cleanups."""
    pidfile = run_dir / "supervisor.pid"
    if _terminal(run_dir):
        print("ALREADY_TERMINAL")
        return 6
    if proc.identify(pid, pidfile) != "gone":
        return _kill_failed("the supervisor could not be identified as gone before the cleanup")
    containers = _leftover_containers(run_dir, run_id, deadline)
    if proc.identify(pid, pidfile) != "gone":
        return _kill_failed("the supervisor could not be identified as gone before the work directory cleanup")
    work = _leftover_work_dir(out, run_dir, run_id, containers)
    print("NO_TERMINAL_RECORD")
    print("CLEANUP containers=%s work_dir=%s" % (containers, work), flush=True)
    return 7


def kill_command(args) -> int:
    run_id = args.run_id
    out = Path(args.out).resolve()
    run_dir = out / "runs" / run_id
    if not sandbox.RUN_RE.fullmatch(run_id) or not run_dir.is_dir():
        print("RUN_NOT_FOUND")
        return 5
    # One budget for the whole command, so the pid wait, the lock wait and the docker calls together stay under 5 s.
    deadline = time.monotonic() + KILL_BUDGET_S
    pid = _wait_pid(run_dir, 1.5)
    if pid is None:
        return _kill_failed("the supervisor pid is not readable")
    pidfile = run_dir / "supervisor.pid"
    identity = proc.identify(pid, pidfile)  # R10: verify the supervisor behind the pid before anything else
    if identity == "unknown":
        return _kill_failed("the process at the recorded pid could not be identified")
    if identity == "gone":
        return _gone_outcome(out, run_dir, run_id, pid, deadline)
    printed = False
    try:
        with commit_lock(run_dir, wait_s=max(0.1, min(3.0, deadline - time.monotonic() - 1.0))):
            # Identity is established again at the write: the first check may be older than the wait for the lock.
            identity = proc.identify(pid, pidfile)
            if identity == "alive":
                if _terminal(run_dir):
                    print("ALREADY_TERMINAL")
                    return 6
                request = {"requested_at_utc": utc_now(), "reason": "operator kill command", "source": "CLI_KILL"}
                _write_json(run_dir / "kill.request", request)
                # And again before the acknowledgement. A supervisor that has ended since the write is not a reason to withhold it:
                # the request was written while the supervisor was verified alive. An identity that cannot be established is.
                if proc.identify(pid, pidfile) != "unknown":
                    printed = _print_ack("KILL_ACKNOWLEDGED run_id=%s" % run_id)
                    if printed:  # F4: the acknowledgement is recorded only after the line was delivered, under the same lock
                        _write_json(run_dir / "kill.request", dict(request, acknowledged_at_utc=utc_now()))
                else:
                    identity = "unknown"
    except OSError as exc:
        return _kill_failed(str(exc))
    if identity == "unknown":
        return _kill_failed("the supervisor could not be identified when the request was written")
    if identity == "gone":  # it ended while the command waited for the lock; nothing was written
        return _gone_outcome(out, run_dir, run_id, pid, deadline)
    _mark_cancelling(out, run_dir, run_id)
    # A container may still be starting, so look again once before returning.
    sandbox.LABEL_TIMEOUT_S = max(0.2, min(2.0, (deadline - time.monotonic()) / 4))
    sandbox.remove_by_label(run_id)
    time.sleep(0.15)
    if deadline - time.monotonic() > 0.5:  # the second look only if time is left in the budget
        sandbox.LABEL_TIMEOUT_S = max(0.2, min(2.0, (deadline - time.monotonic()) / 2))
        sandbox.remove_by_label(run_id)
    if not printed:
        return 1  # the acknowledgement could not be delivered, so nothing further can be reported either
    observed = _await_gone(pid, pidfile, min(deadline, time.monotonic() + 1.5))
    print("TERMINATION_OBSERVED" if observed else "TERMINATION_NOT_OBSERVED", flush=True)
    return 0
