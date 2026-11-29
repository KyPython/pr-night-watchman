"""Test stage, Kiro test-stage session, 2026-11-29, DRAFT. Helpers for the policy-2 pilot tests (spec section 12.6, P09 to P19).

Everything is synthetic: tiny repositories, tiny fake Node tools, canned rows. Nothing touches LamportLogic, any clone of it,
/Users/ky/BuildLogic or GitHub. No real LamportLogic image is built here.

==========================================================================================================
INTERFACE CONTRACT FIXED BY THE TEST STAGE FOR POLICY 2 (the implementation session must meet it)
Section 12.6 names paths and flags only as PROPOSED. These are the minimal choices, consistent with the policy-1 contract in
pilot_synth.py. Policy-1 commands and flags are unchanged. Every choice below is listed in the stage report.

Files (all new, all inside the pilot directory)
  pilot/policy-node.json         the policy-2 file (P09, P14, P17). Its `image` is the built image, `name@sha256:<digest>`.
  pilot/build_image.py           image build tool (P10, P11), `python3 pilot/build_image.py build ...`
  pilot/node-image/run-check     the in-image wrapper (P12, P13), a POSIX `sh` script (I8), executable, baked at /opt/prnw/run-check
  pilot/replay.py               gains the options and subcommands below; the policy-1 behaviour of every existing command is unchanged

build_image.py build  (P10, P11)
  --mirror DIR --commit SHA40 --base-image node@sha256:<64 hex> --pm pnpm|npm --pm-version X.Y.Z --image-name NAME
  --record FILE --context-dir DIR [--dry-run] [--min-free-bytes N] [--host-free-bytes N] [--vm-free-bytes N|UNKNOWN]
  The inputs are read from git OBJECTS of --mirror at --commit (never from a work tree). Install inputs: the lockfile
  (pnpm-lock.yaml for pnpm, package-lock.json for npm), pnpm-workspace.yaml if present, the root package.json, every
  packages/*/package.json and a .npmrc if present. The context directory receives only: Dockerfile, run-check (a copy of the
  wrapper), manifest.sha256 (sha256sum format, `<hex>  <path>`, sorted by path) and inputs/<path> for each input.
  --dry-run runs no container command and writes the plan; --host-free-bytes and --vm-free-bytes replace the readings (a test
  hook; a real build reads the host disk and the Docker VM). Without --vm-free-bytes a dry run records the VM figure UNKNOWN.
  Exit 0 = record written. Exit 1 = the build itself failed (record written with status FAILED, no fallback). Exit 2 = refusal,
  record and image NOT created, token in stdout or stderr:
    BASE_NOT_PINNED (not node@sha256:<64 hex>)   PM_VERSION_NOT_PINNED (not an exact X.Y.Z)   COMMIT_NOT_PINNED (not 40 hex or
    not in the mirror)   SECRET_IN_CONTEXT (a token-shaped value or credential in a file that would enter the context)
    DISK_INSUFFICIENT (a free figure below --min-free-bytes)   DISK_UNREADABLE (a figure UNKNOWN)
  Record (JSON) keys: status "PLANNED"|"BUILT"|"FAILED"; dry_run; base_image; package_manager {name, version, reported_version};
  commit; inputs [{path, sha256, git_blob}] sorted by path; install_command [argv]; scripts_disabled (true); scripts_run [] (an
  entry would be {package, script, reason, result}); files {dockerfile, wrapper, manifest} each {path, sha256}; image_ref
  `name@sha256:<digest>`; image_size_bytes; disk {host_free_before, host_free_after, vm_free_before, vm_free_after}; duration_s;
  command_log [argv] (every container-runtime command, planned in a dry run); network_for_checks "none"; reproducible false;
  reproducibility_note (non-empty text). In a dry run the facts that need a real build (reported_version, image_ref,
  image_size_bytes, duration_s, disk *_after) are the string "NOT_BUILT". A figure that could not be read is "UNKNOWN".
  A real build ends by running the built image with --network=none --pull=never and records smoke {network: "none", exit_code}.

In-image wrapper  pilot/node-image/run-check  (P12, P13)
  run-check [--with-scripts] <tool> <package_dir> [tool args...]       tool in tsc|eslint|jest; package_dir like packages/pkg-a
  Environment hooks (defaults are the real paths): PRNW_WORK=/work  PRNW_OPT=/opt/repo  PRNW_MANIFEST=/opt/prnw/manifest.sha256
  PRNW_TMP=/tmp  PRNW_COPY_CAP_BYTES=67108864. The work copy is $PRNW_TMP/w.
  Exit codes: tool's own code, except 75 and 76 from the tool become 1; 75 = drift (reason line `DRIFT: <path> ...` naming the FIRST
  differing path in manifest order; a path missing in /work, or a packages/*/package.json in /work that is not in the manifest, is
  drift); 76 = setup failure (reason line starting `SETUP:`: copy over the cap, copy failed, unknown tool). The guard runs first,
  so on 75 nothing is copied and no tool runs. The tool is run as `node $PRNW_OPT/node_modules/.bin/<tool>` with cwd
  $PRNW_TMP/w/<package_dir>. The wrapper links $PRNW_TMP/w/node_modules to $PRNW_OPT/node_modules and, if it exists,
  $PRNW_TMP/w/<package_dir>/node_modules to $PRNW_OPT/<package_dir>/node_modules. Tool arguments the wrapper adds: jest gets
  `--cacheDirectory <path under $PRNW_TMP>`, eslint gets `--no-cache`, tsc gets `--noEmit`. Its output has one line starting
  `SIBLINGS_RESOLVE_TO_BAKED_SOURCE:` naming the baked sibling packages (comma separated) or `none`.

replay.py additions
  check-policy --profile node --build-record FILE [--runtime-digest sha256:HEX] [--repo-id ID]
      The policy-2 lint (P15). Without --profile the policy-1 lint runs, unchanged. Tokens (stderr, exit 2): IMAGE_NOT_PINNED,
      IMAGE_NAME_MISMATCH (name differs from the record), IMAGE_DIGEST_MISMATCH (differs from the record), IMAGE_RUNTIME_MISMATCH
      (differs from --runtime-digest, which a real run reads from the runtime), REPO_ID_NOT_ALLOWED, SUPPLIED_EVIDENCE_FORBIDDEN,
      FORBIDDEN_ARGV (also argv[0] not `node` or the wrapper path, a shell, a path outside the allowed set), LIMIT_MISMATCH.
  fixture ... --reversed        base := the PR head, head := the PR base; the repository holds both histories (P16, I7)
  aggregate --rows F --out D --profile node
      Adds to aggregate.json: p2_rows {str(pr): label}, p2_check_labels {str(pr): {check_id: label}}, p2_label_counts {label: n},
      p2_baseline_runs (n). Labels: PASS | FAIL_NEW | FAILS_ON_BASE | BASELINE_UNKNOWN | NOT_VERIFIABLE_DRIFT |
      NOT_VERIFIABLE_SETUP | NO_APPLICABLE_CHECKS | BUDGET_EXCEEDED. A row may carry `baseline` {run_id, trace_sha256, verify
      {exit_code,result}, cites, executed [{id, exit_code}], runtime_s}; an executed entry may carry `wrapper_reason` and
      `stdout_sha256`. Rules: any executed exit 75 (head or baseline) -> NOT_VERIFIABLE_DRIFT; else any 76 -> NOT_VERIFIABLE_SETUP;
      else per failing head check: baseline executed it and it failed -> FAILS_ON_BASE, passed -> FAIL_NEW, baseline absent or
      did not execute it -> BASELINE_UNKNOWN. A NOT_VERIFIABLE_* row is not in failure_class_counts. FAIL_NEW rows have
      failure_class UNCLASSIFIED. FAILS_ON_BASE with both stdout hashes gets p2_pointer {head_stdout_sha256, base_stdout_sha256}
      in aggregate.json p2_pointers[str(pr)]. A baseline missing run_id, trace_sha256 or verify exits 2 with ROW_FIELD_MISSING.
  compare --policy1 results.json --policy2 results.json --out DIR      writes DIR/comparison.json and DIR/comparison.md (P18)
      Exit 2 with PR_SET_MISMATCH (nothing written) if the two selections do not list the same PR numbers.
  pre-replay-report --mirror DIR --cutoff SHA --n N --policy FILE --build-record FILE --out FILE
                    [--clean-records F] [--peaks F] [--dropped F] [--proofs F] [--runtime-digest sha256:HEX]
      Offline (no container command, no network, no write to the mirror). JSON: cutoff_sha, n, policy_sha256, image_ref, offline
      true, prs [{number, head_matches_baked, base_matches_baked, first_difference_head, first_difference_base, verifiable}],
      verifiable_count, not_verifiable_count, clean_snapshot_records, peaks, i6, i7, dropped_candidates. Anything not supplied is the
      string "UNKNOWN", never omitted or estimated.
  run --profile node --build-record F --pre-replay-report F [--runtime-digest sha256:HEX] (plus the policy-1 run flags)
      Extra refusals (exit 2, nothing written): PRE_REPLAY_REPORT_MISSING, PRE_REPLAY_REPORT_MISMATCH (its policy_sha256 or
      image_ref differs), AUTHORIZATION_INCOMPLETE (the authorization text lacks the policy file SHA-256 or the image digest).
      Policy-1 refusals (AUTHORIZATION_MISSING, AUTHORIZATION_WORDING) apply unchanged.

comparison.json: {"policy1": {...}, "policy2": {...}, "pr_numbers": [...], "ci_comparison": "NOT_MEASURED"|"MEASURED"}; each column has
  outcome_counts, budget_exceeded, no_applicable_checks, coverage {numerator, denominator}, omissions, runtime_median_s,
  runtime_max_s, cleanup_not_removed, pass_prs, fail_new_prs, fails_on_base_prs, not_verifiable_drift_prs,
  not_verifiable_setup_prs, baseline_unknown_prs, baseline_runtime_median_s, baseline_runtime_max_s, verify_not_pass. Each count
  field is {"count": k, "denominator": n}. In the policy-1 column the fields that exist only in policy 2 are the string
  "NOT_APPLICABLE". verify_not_pass counts runs whose verify result is not PASS; its denominator is the head runs plus (policy 2
  only) the baseline runs. The policy-1 fields outcome_counts, budget_exceeded, no_applicable_checks, coverage, omissions, runtime_median_s,
  runtime_max_s, cleanup_not_removed are the recorded values of the policy-1 results.json aggregate, unchanged.
comparison.md must contain, as literal text: `CI COMPARISON NOT MEASURED` when no row has a KNOWN CI result; both columns' headings
  `POLICY 1` and `POLICY 2`; denominators as "<k> of <n>"; a paragraph starting `VALUE QUESTION:` that names CI and `verify` and
  says a count of zero `does not show`; a line `SAMPLE: ... supports no claim beyond them`; a line with `design properties` and
  `not a measured gain`; an empty line `DECISION:`. It contains none of FORBIDDEN_PHRASES.
==========================================================================================================
"""
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

import pilot_synth as ps

REPO = ps.REPO
PILOT_DIR = ps.PILOT_DIR
BUILD_IMAGE = PILOT_DIR / "build_image.py"
# PNW_P2_WRAPPER_OVERRIDE is a test-stage VALIDATION hook only: it lets the test author point the wrapper tests at a scratch reference
# script to prove the tests are satisfiable. The implementation stage must not set it; the stage report records that it was unset.
WRAPPER_SRC = Path(os.environ.get("PNW_P2_WRAPPER_OVERRIDE") or PILOT_DIR / "node-image" / "run-check")
POLICY_NODE = Path(os.environ.get("PNW_P2_POLICY_OVERRIDE") or PILOT_DIR / "policy-node.json")   # override: validation hook, see WRAPPER_SRC
WRAPPER_PATH = "/opt/prnw/run-check"
SPEC_COMMIT = "c55fe2c"
NODE_BASE = "node@sha256:" + "b" * 64
GOOD_DIGEST = "sha256:" + "c" * 64
RECORD_NAME = "prnw-node-test"
SECRET_SENTINEL = "npm_P2SENTINELTOKEN0123456789abcdefABCDEF"
# built at run time so no tracked file holds a credential-shaped literal (R12 repo guard)
ENV_SENTINEL = "P2ENVSENTINEL_gh" + "p_" + "0123456789abcdefABCDEF" + "0123456789ab"
CANDIDATES = {"gate_validate", "gate_unit", "tsc_auth", "tsc_security", "tsc_billing", "eslint_billing", "jest_billing",
              "jest_security", "deps_drift"}
P2_LIMITS = {"cpus": 1.0, "memory": "1g", "pids": 256, "tmpfs_size": "256m", "stdout_cap_bytes": 65536, "step_timeout_s": 300,
             "run_timeout_s": 900, "max_model_calls": 2, "max_tool_calls": 8, "diff_max_bytes": 200000, "model_timeout_s": 120}
MISSING_IMAGE_MSG = ("MISSING IMAGE: this test needs a local Node image given as PNW_P2_NODE_IMAGE (a name@sha256:<digest> reference "
                     "present in `docker images`). None exists on this machine; the implementation stage pulls the pinned image. "
                     "NOT RUN, not skipped.")


# ---------------------------------------------------------------- failure helpers
def missing(what):
    pytest.fail("MISSING IMPLEMENTATION: %s" % what, pytrace=False)


def require_file(path, what):
    if not Path(path).is_file():
        missing("%s does not exist yet (%s)" % (what, path))


def node_dir():
    n = shutil.which("node")
    if not n:
        pytest.fail("HOST PREREQUISITE MISSING: `node` is not on PATH; the wrapper tests run a fake tool with the host node", pytrace=False)
    return str(Path(n).parent)


def node_image():
    ref = os.environ.get("PNW_P2_NODE_IMAGE", "")
    if not ref:
        pytest.fail(MISSING_IMAGE_MSG, pytrace=False)
    cp = subprocess.run([shutil.which("docker") or "docker", "image", "inspect", ref], capture_output=True, text=True)
    if cp.returncode != 0:
        pytest.fail(MISSING_IMAGE_MSG + " (`docker image inspect %s` failed)" % ref, pytrace=False)
    return ref


def run_py(script, *args, env, timeout=300, cwd=None):
    require_file(script, "the policy-2 tool")
    return subprocess.run([sys.executable, str(script), *[str(a) for a in args]], env=env, capture_output=True, text=True,
                          timeout=timeout, cwd=str(cwd) if cwd else None, stdin=subprocess.DEVNULL)


def p2_pilot(*args, env, timeout=900):
    """Run replay.py. An argparse usage error means the new option or subcommand is not implemented yet."""
    cp = ps.pilot(*args, env=env, timeout=timeout)
    if cp.returncode == 2 and ("invalid choice" in cp.stderr or "unrecognized arguments" in cp.stderr
                               or "the following arguments are required" in cp.stderr):
        missing("replay.py rejects the policy-2 interface: %s" % cp.stderr.strip().splitlines()[-1][:200])
    return cp


def text(cp):
    return cp.stdout + cp.stderr


# ---------------------------------------------------------------- git helpers
def blob_text(synth, commit, path):
    p = subprocess.run(["git", "-C", str(synth.path), "show", "%s:%s" % (commit, path)], capture_output=True)
    return p.stdout if p.returncode == 0 else None


def git_show(rev_path):
    p = subprocess.run(["git", "-C", str(REPO), "show", rev_path], capture_output=True)
    return p.stdout if p.returncode == 0 else None


# ---------------------------------------------------------------- a synthetic Node repository
PNPM_FILES = {
    "package.json": '{"name":"root","private":true,"packageManager":"pnpm@10.30.3"}\n',
    "pnpm-workspace.yaml": "packages:\n  - 'packages/*'\n",
    "pnpm-lock.yaml": "lockfileVersion: '9.0'\n# lock-v1\n",
    "packages/a/package.json": '{"name":"@x/a","version":"1.0.0"}\n',
    "packages/b/package.json": '{"name":"@x/b","version":"1.0.0"}\n',
    "packages/a/src/index.ts": "export const a = 1;\n",
    "docs/readme.md": "docs\n",
    "scripts/gate.js": "console.log('gate');\n",
}
NPM_FILES = {
    "package.json": '{"name":"tiny","version":"1.0.0","private":true}\n',
    "package-lock.json": '{"name":"tiny","version":"1.0.0","lockfileVersion":3,"requires":true,"packages":{"":{"name":"tiny","version":"1.0.0"}}}\n',
    "src/index.js": "module.exports = 1;\n",
}


def node_repo(path, pm="pnpm", extra=None):
    """A synthetic repository with a committed .env holding a sentinel (it must never reach the build context)."""
    s = ps.Synth(path)
    files = dict(PNPM_FILES if pm == "pnpm" else NPM_FILES)
    files[".env"] = "SECRET=%s\n" % ENV_SENTINEL
    files.update(extra or {})
    s.commit(files, "Initial commit")
    return s


def input_paths(synth, commit, pm="pnpm"):
    out = []
    names = subprocess.run(["git", "-C", str(synth.path), "ls-tree", "-r", "--name-only", commit], capture_output=True, text=True).stdout.split("\n")
    lock = "pnpm-lock.yaml" if pm == "pnpm" else "package-lock.json"
    for n in names:
        if n in (lock, "pnpm-workspace.yaml", "package.json", ".npmrc") or (n.startswith("packages/") and n.count("/") == 2 and n.endswith("/package.json")):
            out.append(n)
    return sorted(out)


def expected_inputs(synth, commit, pm="pnpm"):
    res = []
    for p in input_paths(synth, commit, pm):
        data = blob_text(synth, commit, p)
        blob = subprocess.run(["git", "-C", str(synth.path), "rev-parse", "%s:%s" % (commit, p)], capture_output=True, text=True).stdout.strip()
        res.append({"path": p, "sha256": hashlib.sha256(data).hexdigest(), "git_blob": blob})
    return res


def make_record(synth, commit, pm="pnpm", digest=GOOD_DIGEST, name=RECORD_NAME):
    """A build record as the pilot tooling needs to read it. Written by the test, not by build_image.py, so the lint, the report
    and the run tests do not depend on the build tool."""
    return {"status": "BUILT", "dry_run": False, "base_image": NODE_BASE, "commit": commit,
            "package_manager": {"name": pm, "version": "10.30.3", "reported_version": "10.30.3"},
            "inputs": expected_inputs(synth, commit, pm), "install_command": ["pnpm", "install", "--frozen-lockfile", "--ignore-scripts"],
            "scripts_disabled": True, "scripts_run": [], "image_ref": "%s@%s" % (name, digest), "image_size_bytes": 1,
            "network_for_checks": "none", "reproducible": False}


# ---------------------------------------------------------------- the policy-2 policy
def make_policy2(record, repo_id=ps.TEST_REPO_ID, checks=None, limits=None, image=None):
    lim = dict(P2_LIMITS)
    lim.update(limits or {})
    tmp_env = {"HOME": "/tmp", "NODE_OPTIONS": "--max-old-space-size=384"}
    pol = {"policy_version": 1, "allowed_repo_ids": [repo_id], "image": image or record["image_ref"], "limits": lim, "checks": checks or [
        {"id": "gate_validate", "argv": ["node", "scripts/validate-ai-monetization-gate.js"], "env": {"NODE_OPTIONS": "--max-old-space-size=384"},
         "applies_when": ["scripts/**"], "timeout_s": 300, "kind": "verification"},
        {"id": "tsc_auth", "argv": [WRAPPER_PATH, "tsc", "packages/auth"], "env": tmp_env, "applies_when": ["packages/auth/**"],
         "timeout_s": 300, "kind": "verification"},
        {"id": "jest_billing", "argv": [WRAPPER_PATH, "jest", "packages/billing", "--runInBand"], "env": tmp_env,
         "applies_when": ["packages/billing/**"], "timeout_s": 300, "kind": "verification"},
        {"id": "deps_drift", "argv": [WRAPPER_PATH, "tsc", "packages/auth"], "env": tmp_env,
         "applies_when": ["pnpm-lock.yaml", "pnpm-workspace.yaml", "package.json", "**/package.json"], "timeout_s": 300,
         "kind": "verification"}]}
    return pol


def write_json(path, obj):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(obj, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return Path(path)


# ---------------------------------------------------------------- the wrapper's synthetic world
TOOL_JS = r"""const path = require('path'), fs = require('fs');
console.log('TOOL_RAN ' + path.basename(__filename) + ' cwd=' + process.cwd());
console.log('TOOL_ARGV1 ' + process.argv[1]);
console.log('TOOL_ARGS ' + JSON.stringify(process.argv.slice(2)));
const r1 = fs.realpathSync(require.resolve('dep-root', {paths: [process.cwd()]}));
const r2 = fs.realpathSync(require.resolve('dep-a', {paths: [process.cwd()]}));
console.log('RESOLVED ' + r1 + ' ' + r2);
fs.writeFileSync('tool-out.txt', 'x');
process.exit(parseInt(process.env.FAKE_EXIT || '0', 10));
"""


class WrapperWorld:
    """Fake /work, /opt/repo, /opt/prnw/manifest.sha256 and /tmp as plain directories under one scratch root."""
    INSTALL_INPUTS = ["package.json", "packages/pkg-a/package.json", "packages/pkg-b/package.json", "pnpm-lock.yaml", "pnpm-workspace.yaml"]

    def __init__(self, base):
        self.base = Path(base)
        self.work, self.opt, self.tmp = self.base / "work", self.base / "opt-repo", self.base / "tmp"
        self.manifest = self.base / "prnw" / "manifest.sha256"
        files = {"package.json": '{"name":"root"}\n', "pnpm-workspace.yaml": "packages:\n  - 'packages/*'\n",
                 "pnpm-lock.yaml": "lock-v1\n", "tsconfig.base.json": "{}\n", "packages/pkg-a/package.json": '{"name":"pkg-a"}\n',
                 "packages/pkg-a/src/index.ts": "export const a = 1;\n", "packages/pkg-b/package.json": '{"name":"pkg-b"}\n',
                 "packages/pkg-b/src/index.ts": "export const b = 1;\n", "scripts/gate.js": "console.log(1)\n",
                 "docs/guide.md": "guide\n"}
        for rel, txt in files.items():
            self.put(self.work, rel, txt)
        self.tmp.mkdir()
        self.put(self.opt, "node_modules/dep-root/index.js", "module.exports = 'root';\n")
        self.put(self.opt, "node_modules/dep-root/package.json", '{"name":"dep-root","main":"index.js"}\n')
        self.put(self.opt, "packages/pkg-a/node_modules/dep-a/index.js", "module.exports = 'a';\n")
        self.put(self.opt, "packages/pkg-a/node_modules/dep-a/package.json", '{"name":"dep-a","main":"index.js"}\n')
        self.put(self.opt, "packages/pkg-b/src/index.ts", "export const b = 'baked';\n")
        for tool in ("tsc", "eslint", "jest"):
            self.put(self.opt, "node_modules/.bin/" + tool, TOOL_JS)
        self.write_manifest()

    @staticmethod
    def put(root, rel, txt):
        p = Path(root) / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(txt, encoding="utf-8")

    def write_manifest(self):
        lines = ["%s  %s" % (ps.sha256_path(self.work / r), r) for r in sorted(self.INSTALL_INPUTS)]
        self.manifest.parent.mkdir(parents=True, exist_ok=True)
        self.manifest.write_text("\n".join(lines) + "\n", encoding="utf-8")

    def env(self, **extra):
        e = {"PATH": "%s:/usr/bin:/bin" % node_dir(), "PRNW_WORK": str(self.work), "PRNW_OPT": str(self.opt),
             "PRNW_MANIFEST": str(self.manifest), "PRNW_TMP": str(self.tmp), "HOME": str(self.tmp)}
        e.update(extra)
        return e

    def run(self, *args, **extra_env):
        require_file(WRAPPER_SRC, "the in-image wrapper")
        if not os.access(WRAPPER_SRC, os.X_OK):
            missing("the wrapper %s is not executable" % WRAPPER_SRC)
        return subprocess.run([str(WRAPPER_SRC), *args], env=self.env(**extra_env), capture_output=True, text=True, timeout=120,
                              stdin=subprocess.DEVNULL)

    def fingerprint_readonly(self):
        return {"work": ps.fingerprint(self.work), "opt": ps.fingerprint(self.opt), "manifest": ps.fingerprint(self.manifest.parent)}


# ---------------------------------------------------------------- history for the pre-replay report
def build_drift_history(path):
    """Six PRs, then a revert, cut-off = the revert. The baked lockfile is v3 (the cut-off tree).
    501 src only, lock v1 on both sides      -> head and base drift
    502 lock v1 -> v2                        -> head and base drift
    503 src only, lock v2 on both sides      -> head and base drift
    504 lock v2 -> v3                        -> base drift only (head = v3)
    505 src only, lock v3 on both sides      -> verifiable
    506 lock v3 -> v4                        -> head drift only (base = v3)
    then a non-merge revert of the lock to v3 (the cut-off)"""
    s = node_repo(path)
    R = s.rec

    def lock(v):
        return "lockfile: '9.0'\n# lock-%s\n" % v
    R[501] = s.simple_pr(501, {"packages/a/src/index.ts": "export const a = 2;\n"})
    R[502] = s.simple_pr(502, {"pnpm-lock.yaml": lock("v2")})
    R[503] = s.simple_pr(503, {"packages/a/src/index.ts": "export const a = 3;\n"})
    R[504] = s.simple_pr(504, {"pnpm-lock.yaml": lock("v3")})
    R[505] = s.simple_pr(505, {"packages/a/src/index.ts": "export const a = 5;\n"})
    R[506] = s.simple_pr(506, {"pnpm-lock.yaml": lock("v4")})
    R["cutoff"] = s.commit({"pnpm-lock.yaml": lock("v3")}, "Revert the lock to v3 (#999)")
    return s


# ---------------------------------------------------------------- canned rows with baselines
def brow(n, outcome, executed=(), baseline=None, reasons=(), cites=(), applicable=None, **kw):
    ids = [i for i, _c in executed]
    ex = [{"id": i, "exit_code": c} for i, c in executed]
    r = ps.row(n, outcome, reasons=reasons, applicable=ids if applicable is None else applicable, selected=ids, executed=executed,
               cites=cites, **kw)
    r["executed"] = ex
    if baseline is not None:
        r["baseline"] = baseline
    return r


def base_run(n, executed, cites=("BASECITE_%d" % 9,), verify="PASS", runtime=2.0):
    return {"run_id": "run_base_%03d" % n, "trace_sha256": "%064x" % (n + 1000), "verify": {"exit_code": 0 if verify == "PASS" else 1, "result": verify},
            "cites": list(cites), "executed": [{"id": i, "exit_code": c} for i, c in executed], "runtime_s": runtime}


def aggregate_json(rows, tmp, env, profile="node", name="agg"):
    rows_file = Path(tmp) / (name + "-rows.json")
    rows_file.write_text(json.dumps(rows), encoding="utf-8")
    out = Path(tmp) / name
    args = ["aggregate", "--rows", rows_file, "--out", out]
    if profile:
        args += ["--profile", profile]
    cp = p2_pilot(*args, env=env)
    return cp, out


def read_agg(out):
    return json.loads((Path(out) / "aggregate.json").read_text(encoding="utf-8"))


def p2_rows():
    """Eight policy-2 rows covering every label."""
    return [
        brow(1, "CHECKS-FAILED", [("tsc_auth", 1)], baseline=base_run(1, [("tsc_auth", 1)], cites=("BASECITE_1",)), cites=("HEADCITE_1",)),
        brow(2, "CHECKS-FAILED", [("jest_billing", 1)], baseline=base_run(2, [("jest_billing", 0)]), cites=("HEADCITE_2",)),
        brow(3, "INCONCLUSIVE", reasons=["BUDGET_EXCEEDED"]),
        brow(4, "INCONCLUSIVE", reasons=["NO_APPLICABLE_CHECKS"]),
        brow(5, "CHECKS-FAILED", [("deps_drift", 75)], cites=("HEADCITE_5",)),
        brow(6, "CHECKS-FAILED", [("tsc_security", 76)], cites=("HEADCITE_6",)),
        brow(7, "CHECKS-PASSED", [("gate_unit", 0)], cites=("HEADCITE_7",)),
        brow(8, "CHECKS-FAILED", [("eslint_billing", 1)], baseline=base_run(8, [("tsc_auth", 0)]), cites=("HEADCITE_8",)),
    ]


def p1_rows():
    return [
        ps.row(1, "CHECKS-FAILED", applicable=["py_ast"], selected=["py_ast"], executed=[("py_ast", 1)], cites=["P1CITE_1"]),
        ps.row(2, "CHECKS-FAILED", applicable=["py_ast"], selected=["py_ast"], executed=[("py_ast", 1)], cites=["P1CITE_2"]),
        ps.row(3, "INCONCLUSIVE", ["BUDGET_EXCEEDED"]),
        ps.row(4, "INCONCLUSIVE", ["NO_APPLICABLE_CHECKS"], runtime=2.0),
        ps.row(5, "INCONCLUSIVE", ["NO_APPLICABLE_CHECKS"], runtime=3.0),
        ps.row(6, "INCONCLUSIVE", ["NO_APPLICABLE_CHECKS"], runtime=4.0),
        ps.row(7, "INCONCLUSIVE", ["NO_APPLICABLE_CHECKS"], runtime=5.0),
        ps.row(8, "INCONCLUSIVE", ["NO_APPLICABLE_CHECKS"], runtime=6.0),
    ]


def results_doc(rows, agg, numbers=None):
    nums = numbers or [r["pr_number"] for r in rows]
    return {"cutoff_sha": "7094ba053e39be8d990261c2338e5aa06bc8bb6d", "n": len(nums), "replayed_count": len(nums),
            "selection": {"selected": [{"number": k} for k in nums]}, "rows": rows, "aggregate": agg, "decision": "",
            "no_threshold_set_in_advance": True}
