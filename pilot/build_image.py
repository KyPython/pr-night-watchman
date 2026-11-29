#!/usr/bin/env python3
"""PR Night-Watchman pilot, policy 2: image build tool (spec 12.6, P10 and P11). Operator tooling, not product code.

DRAFT, implementation stage, 2026-11-29. Standard library only. The contract is the docstring of tests/pilot/p2_synth.py.

    python3 pilot/build_image.py build --mirror DIR --commit SHA40 --base-image node@sha256:<64 hex> --pm pnpm|npm
        --pm-version X.Y.Z --image-name NAME --record FILE --context-dir DIR [--dry-run] [--min-free-bytes N]
        [--host-free-bytes N] [--vm-free-bytes N|UNKNOWN]

Install inputs are read from git OBJECTS of the mirror at the commit, never from a work tree. The build context receives only the
Dockerfile, the wrapper, manifest.sha256 and inputs/<path>. The tool never pushes, saves, exports or logs in, and passes no
build argument or secret. Exit 0 = record written; 1 = the build failed (record written, status FAILED, no fallback);
2 = refusal (no record, no image).
"""
import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

PILOT_DIR = Path(__file__).resolve().parent
WRAPPER_SRC = PILOT_DIR / "node-image" / "run-check"
BASE_RE = re.compile(r"node@sha256:[0-9a-f]{64}")
VERSION_RE = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
SHA_RE = re.compile(r"[0-9a-f]{40}")
NAME_RE = re.compile(r"[a-z0-9][a-z0-9._/\-]*")
DEFAULT_MIN_FREE_BYTES = 8 * 1024 ** 3   # the spec's peak-build estimate (5 to 8 GB); an INFERENCE, recorded in the plan
SECRET_PATTERNS = [
    re.compile(r"npm_[A-Za-z0-9]{20,}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"xox[abprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
]
NPMRC_SECRET_PATTERNS = [re.compile(r"_auth(Token)?\s*[=:]", re.I), re.compile(r"_password\s*[=:]", re.I),
                         re.compile(r"^\s*//[^\s]*:", re.M)]   # any registry-scoped line; a clean .npmrc has none
NOTE = ("A rebuild is not bit-reproducible and may give a different digest. The digest in the policy is the one in this record.")


class Refusal(Exception):
    def __init__(self, token, message):
        super().__init__(message)
        self.token, self.message = token, message


def sha256_bytes(b):
    return hashlib.sha256(b).hexdigest()


def sha256_file(p):
    return sha256_bytes(Path(p).read_bytes())


def git(mirror, *args, text=False):
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": "/nonexistent", "GIT_CONFIG_GLOBAL": "/dev/null",
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0", "GIT_ALLOW_PROTOCOL": "file", "LC_ALL": "C"}
    p = subprocess.run(["git", "-C", str(mirror), *args], env=env, capture_output=True, stdin=subprocess.DEVNULL)
    return p.returncode, (p.stdout.decode("utf-8", errors="replace") if text else p.stdout)


def input_paths(entries, pm):
    """entries: (mode, path) of every file in the commit tree. Returns the install input paths, sorted."""
    lock = "pnpm-lock.yaml" if pm == "pnpm" else "package-lock.json"
    out = []
    for mode, p in entries:
        parts = p.split("/")
        if p in (lock, "pnpm-workspace.yaml", "package.json", ".npmrc") or (len(parts) == 3 and parts[0] == "packages" and parts[2] == "package.json"):
            out.append((mode, p))
    return sorted(out, key=lambda e: e[1])


def tree_entries(mirror, commit):
    rc, out = git(mirror, "ls-tree", "-r", "-z", commit, text=True)
    if rc != 0:
        raise Refusal("COMMIT_NOT_PINNED", "the tree of the commit cannot be listed")
    entries = []
    for rec in out.split("\0"):
        if not rec:
            continue
        meta, path = rec.split("\t", 1)
        entries.append((meta.split()[0], path))
    return entries


def read_inputs(mirror, commit, pm):
    entries = input_paths(tree_entries(mirror, commit), pm)
    names = {p for _m, p in entries}
    lock = "pnpm-lock.yaml" if pm == "pnpm" else "package-lock.json"
    for need in (lock, "package.json"):
        if need not in names:
            raise Refusal("INPUT_MISSING", "%s is not in the commit" % need)
    inputs = []
    for mode, p in entries:
        if mode not in ("100644", "100755"):
            raise Refusal("INPUT_NOT_REGULAR", "%s is not a regular file in the commit" % p)
        rc, blob = git(mirror, "rev-parse", "%s:%s" % (commit, p), text=True)
        rc2, data = git(mirror, "cat-file", "blob", blob.strip())
        if rc != 0 or rc2 != 0:
            raise Refusal("INPUT_MISSING", "%s cannot be read from the commit" % p)
        inputs.append({"path": p, "sha256": sha256_bytes(data), "git_blob": blob.strip(), "_data": data})
    return inputs


def scan_secrets(items):
    """items: (label, bytes). Refuse without echoing the matched text."""
    for label, data in items:
        text = data.decode("utf-8", errors="replace")
        pats = SECRET_PATTERNS + (NPMRC_SECRET_PATTERNS if os.path.basename(label) == ".npmrc" else [])
        for pat in pats:
            if pat.search(text):
                raise Refusal("SECRET_IN_CONTEXT", "%s holds a token-shaped value or credential; the build context must hold none" % label)


def install_command(pm, pm_version):
    if pm == "pnpm":
        return ["pnpm", "install", "--frozen-lockfile", "--ignore-scripts", "--filter", "./packages/*"]
    return ["npm", "ci", "--ignore-scripts"]


def dockerfile_text(base, pm, pm_version, command):
    # The package manager is fetched at build time only when the base image does not already hold exactly that version.
    return "\n".join([
        "FROM %s" % base,
        "RUN [ \"$(%s --version 2>/dev/null)\" = \"%s\" ] || npm install -g --ignore-scripts %s@%s" % (pm, pm_version, pm, pm_version),
        "WORKDIR /opt/repo",
        "COPY inputs/ /opt/repo/",
        "RUN %s" % " ".join(shlex.quote(a) for a in command),
        "COPY manifest.sha256 /opt/prnw/manifest.sha256",
        "COPY run-check /opt/prnw/run-check",
        "RUN chmod 0755 /opt/prnw/run-check && chmod -R a+rX /opt/repo /opt/prnw",
        ""])


def parse_free(value, what):
    if value is None:
        return None
    if value == "UNKNOWN":
        return "UNKNOWN"
    try:
        n = int(value)
    except ValueError:
        raise Refusal("USAGE", "%s must be an integer or UNKNOWN" % what)
    return n


def docker_env():
    keep = ("PATH", "HOME", "DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_CONFIG", "XDG_RUNTIME_DIR", "TMPDIR")
    env = {k: os.environ[k] for k in keep if k in os.environ}
    if "DOCKER_CONFIG" not in env:
        # The docker CLI finds its contexts and plugins (buildx, which `docker build --progress` needs) under $HOME/.docker. A caller
        # may run this tool with HOME pointed at a scratch directory, which hides them and makes `docker build` exit 125. Use the
        # account's own docker config directory when it exists.
        try:
            import pwd
            cfg = Path(pwd.getpwuid(os.getuid()).pw_dir) / ".docker"
            if cfg.is_dir():
                env["DOCKER_CONFIG"] = str(cfg)
        except (ImportError, KeyError, OSError):
            pass
    return env


class Docker:
    def __init__(self, log_path):
        self.log = []
        self.log_path = log_path

    def run(self, argv, timeout=3600, capture_to_log=False):
        self.log.append(list(argv))
        try:
            p = subprocess.run(argv, env=docker_env(), capture_output=True, text=True, errors="replace", timeout=timeout,
                               stdin=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return subprocess.CompletedProcess(argv, 127, "", "%s: %s" % (type(exc).__name__, exc))
        if capture_to_log and self.log_path:
            with open(self.log_path, "a", encoding="utf-8") as f:
                f.write("$ %s\n%s\n%s\n" % (" ".join(argv), p.stdout[-20000:], p.stderr[-20000:]))
        return p


def read_vm_free(docker, base):
    p = docker.run(["docker", "run", "--rm", "--network=none", "--pull=never", base, "df", "-Pk", "/"], timeout=120)
    if p.returncode != 0:
        return "UNKNOWN"
    try:
        return int(p.stdout.strip().splitlines()[-1].split()[3]) * 1024
    except (IndexError, ValueError):
        return "UNKNOWN"


def host_free(path):
    p = Path(path)
    while not p.exists():
        p = p.parent
    try:
        return shutil.disk_usage(str(p)).free
    except OSError:
        return "UNKNOWN"


def write_json(path, obj):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(obj, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def cmd_build(args):
    # ---- refusals: nothing is created before all of them pass ----
    if not BASE_RE.fullmatch(args.base_image or ""):
        raise Refusal("BASE_NOT_PINNED", "--base-image must be node@sha256:<64 hex>")
    if not VERSION_RE.fullmatch(args.pm_version or ""):
        raise Refusal("PM_VERSION_NOT_PINNED", "--pm-version must be an exact X.Y.Z")
    if not SHA_RE.fullmatch(args.commit or ""):
        raise Refusal("COMMIT_NOT_PINNED", "--commit must be a full 40-hex SHA")
    rc, _ = git(args.mirror, "cat-file", "-e", args.commit + "^{commit}")
    if rc != 0:
        raise Refusal("COMMIT_NOT_PINNED", "the commit is not in the mirror")
    if not NAME_RE.fullmatch(args.image_name or ""):
        raise Refusal("USAGE", "--image-name is not a valid image name")
    inputs = read_inputs(args.mirror, args.commit, args.pm)
    if not WRAPPER_SRC.is_file():
        raise Refusal("USAGE", "the wrapper %s does not exist" % WRAPPER_SRC)
    wrapper_bytes = WRAPPER_SRC.read_bytes()
    scan_secrets([(i["path"], i["_data"]) for i in inputs] + [("run-check", wrapper_bytes)])
    command = install_command(args.pm, args.pm_version)
    dockerfile = dockerfile_text(args.base_image, args.pm, args.pm_version, command)
    manifest = "".join("%s  %s\n" % (i["sha256"], i["path"]) for i in inputs)
    scan_secrets([("Dockerfile", dockerfile.encode()), ("manifest.sha256", manifest.encode())])

    context = Path(os.path.abspath(args.context_dir))
    record_path = Path(os.path.abspath(args.record))
    managed = {"Dockerfile", "run-check", "manifest.sha256", "inputs"}
    if context.exists() and any(c.name not in managed for c in context.iterdir()):
        raise Refusal("CONTEXT_NOT_EMPTY", "the context directory holds files this tool did not write; nothing was changed")

    min_free = args.min_free_bytes if args.min_free_bytes is not None else DEFAULT_MIN_FREE_BYTES
    log_path = None if args.dry_run else str(record_path.with_name(record_path.name + ".build.log"))
    docker = Docker(log_path)
    host_before = parse_free(args.host_free_bytes, "--host-free-bytes")
    if host_before is None:
        host_before = host_free(context)
    vm_given = args.vm_free_bytes is not None
    if vm_given:
        vm_before = parse_free(args.vm_free_bytes, "--vm-free-bytes")
    elif args.dry_run:
        vm_before = "UNKNOWN"   # a dry run runs no container command, so it cannot read the VM disk
    else:
        if docker.run(["docker", "image", "inspect", args.base_image], timeout=60).returncode != 0:
            raise Refusal("BASE_NOT_LOCAL", "the base image is not present locally; this tool never pulls")
        vm_before = read_vm_free(docker, args.base_image)
    if host_before == "UNKNOWN" or (vm_before == "UNKNOWN" and (vm_given or not args.dry_run)):
        raise Refusal("DISK_UNREADABLE", "a free-disk figure could not be read; the build does not start")
    for what, v in (("host", host_before), ("vm", vm_before)):
        if v != "UNKNOWN" and v < min_free:
            raise Refusal("DISK_INSUFFICIENT", "the %s free disk (%d bytes) is below the need (%d bytes)" % (what, v, min_free))

    tag = "%s:build" % args.image_name
    plan_commands = [["docker", "build", "--pull=false", "--progress=plain", "-t", tag, "-f", str(context / "Dockerfile"), str(context)],
                     ["docker", "image", "inspect", "--format", "{{.Id}}", tag],
                     ["docker", "run", "--rm", "--network=none", "--pull=never", "<image_ref>", args.pm, "--version"],
                     ["docker", "run", "--rm", "--network=none", "--pull=never", "<image_ref>", "node", "--version"]]
    record = {"status": "PLANNED" if args.dry_run else "BUILDING", "dry_run": bool(args.dry_run), "base_image": args.base_image,
              "package_manager": {"name": args.pm, "version": args.pm_version, "reported_version": "NOT_BUILT"},
              "commit": args.commit, "inputs": [{k: v for k, v in i.items() if k != "_data"} for i in inputs],
              "install_command": command, "scripts_disabled": True, "scripts_run": [], "image_ref": "NOT_BUILT",
              "image_size_bytes": "NOT_BUILT", "duration_s": "NOT_BUILT", "network_for_checks": "none", "reproducible": False,
              "reproducibility_note": NOTE, "peak_need_bytes": min_free,
              "disk": {"host_free_before": host_before, "host_free_after": "NOT_BUILT", "vm_free_before": vm_before,
                       "vm_free_after": "NOT_BUILT"}}

    # ---- the context: only the named files ----
    for name in managed:
        victim = context / name
        if victim.is_dir():
            shutil.rmtree(victim)
        elif victim.exists():
            victim.unlink()
    context.mkdir(parents=True, exist_ok=True)
    (context / "Dockerfile").write_text(dockerfile, encoding="utf-8")
    shutil.copyfile(WRAPPER_SRC, context / "run-check")
    os.chmod(context / "run-check", 0o755)
    (context / "manifest.sha256").write_text(manifest, encoding="utf-8")
    for i in inputs:
        dest = context / "inputs" / i["path"]
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(i["_data"])
    record["files"] = {"dockerfile": {"path": "Dockerfile", "sha256": sha256_file(context / "Dockerfile")},
                       "wrapper": {"path": "run-check", "sha256": sha256_file(context / "run-check")},
                       "manifest": {"path": "manifest.sha256", "sha256": sha256_file(context / "manifest.sha256")}}

    if args.dry_run:
        record["command_log"] = plan_commands
        write_json(record_path, record)
        print("dry run: plan written to %s (no container command was run)" % record_path)
        return 0

    # ---- a real build ----
    record["command_log"] = docker.log
    write_json(record_path, record)   # the inputs are fixed on disk before the build starts
    t0 = time.monotonic()
    failure = None
    p = docker.run(plan_commands[0], capture_to_log=True)
    if p.returncode != 0:
        failure = "docker build exited %d (the install or a step failed; see %s)" % (p.returncode, log_path)
    image_ref = "NOT_BUILT"
    if failure is None:
        p = docker.run(plan_commands[1], capture_to_log=True)
        image_id = p.stdout.strip()
        if p.returncode != 0 or not re.fullmatch(r"sha256:[0-9a-f]{64}", image_id):
            failure = "the built image could not be inspected"
        else:
            image_ref = "%s@%s" % (args.image_name, image_id)
            if docker.run(["docker", "image", "inspect", image_ref], capture_to_log=True).returncode != 0:
                failure = "the runtime cannot start %s by digest (I6 is false for this image store); stop and ask" % image_ref
                image_ref = "NOT_BUILT"
    if failure is None:
        record["image_ref"] = image_ref
        p = docker.run(["docker", "image", "inspect", "--format", "{{.Size}}", image_ref], capture_to_log=True)
        try:
            record["image_size_bytes"] = int(p.stdout.strip())
        except ValueError:
            record["image_size_bytes"] = "UNKNOWN"
        p = docker.run(["docker", "run", "--rm", "--network=none", "--pull=never", image_ref, args.pm, "--version"], capture_to_log=True)
        reported = p.stdout.strip() if p.returncode == 0 else "UNKNOWN"
        record["package_manager"]["reported_version"] = reported
        if reported != args.pm_version:
            failure = "the image reports %s version %s, not the pinned %s" % (args.pm, reported, args.pm_version)
        p = docker.run(["docker", "run", "--rm", "--network=none", "--pull=never", image_ref, "node", "--version"], capture_to_log=True)
        record["smoke"] = {"network": "none", "exit_code": p.returncode}
        if p.returncode != 0 and failure is None:
            failure = "the smoke run of the built image exited %d" % p.returncode
    record["duration_s"] = round(time.monotonic() - t0, 3)
    record["disk"]["host_free_after"] = host_free(context)
    record["disk"]["vm_free_after"] = read_vm_free(docker, args.base_image)
    if failure:
        record["status"] = "FAILED"
        record["failure"] = failure
        record["image_ref"] = "NOT_BUILT"
        record["image_size_bytes"] = "NOT_BUILT"
        docker.run(["docker", "rmi", tag], timeout=120)
    else:
        record["status"] = "BUILT"
        record["build_tag"] = tag   # kept: in this image store the digest reference resolves through the tag
    write_json(record_path, record)
    if record["status"] != "BUILT":
        print("build FAILED: %s" % record.get("failure"), file=sys.stderr)
        return 1
    print("built %s" % record["image_ref"])
    return 0


def build_parser():
    ap = argparse.ArgumentParser(prog="build_image.py", description="PR Night-Watchman pilot: policy-2 image build")
    sub = ap.add_subparsers(dest="command", required=True)
    b = sub.add_parser("build")
    b.add_argument("--mirror", required=True)
    b.add_argument("--commit", required=True)
    b.add_argument("--base-image", required=True)
    b.add_argument("--pm", required=True, choices=["pnpm", "npm"])
    b.add_argument("--pm-version", required=True)
    b.add_argument("--image-name", required=True)
    b.add_argument("--record", required=True)
    b.add_argument("--context-dir", required=True)
    b.add_argument("--dry-run", action="store_true")
    b.add_argument("--min-free-bytes", type=int, default=None)
    b.add_argument("--host-free-bytes", default=None)
    b.add_argument("--vm-free-bytes", default=None)
    b.set_defaults(func=cmd_build)
    return ap


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except Refusal as exc:
        print("%s: %s" % (exc.token, exc.message), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
