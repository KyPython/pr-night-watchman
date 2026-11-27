"""Operator-owned policy file: loading and validation (spec section 5)."""
import hashlib
import json
import re
from pathlib import Path

IMAGE_RE = re.compile(r"[a-z0-9][a-z0-9._/\-]*@sha256:[0-9a-f]{64}")
ID_RE = re.compile(r"[a-z][a-z0-9_]{0,63}")
SIZE_RE = re.compile(r"[0-9]+[kKmMgG]")
KINDS = ("verification", "supplied_evidence")
LIMIT_KEYS = ("cpus", "pids", "stdout_cap_bytes", "step_timeout_s", "run_timeout_s", "max_model_calls", "max_tool_calls",
              "diff_max_bytes", "model_timeout_s")


class PolicyInvalid(Exception):
    pass


def _positive(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and x > 0


def validate(obj) -> dict:
    if not isinstance(obj, dict):
        raise PolicyInvalid("the policy is not a JSON object")
    repos = obj.get("allowed_repo_ids")
    if not isinstance(repos, list) or not repos or not all(isinstance(r, str) and r for r in repos):
        raise PolicyInvalid("allowed_repo_ids must be a non-empty list of strings")
    image = obj.get("image")
    if not isinstance(image, str) or not IMAGE_RE.fullmatch(image):
        raise PolicyInvalid("image must be a digest reference such as name@sha256:<64 hex>")
    lim = obj.get("limits")
    if not isinstance(lim, dict):
        raise PolicyInvalid("limits is missing")
    for k in LIMIT_KEYS:
        if not _positive(lim.get(k)):
            raise PolicyInvalid("limits.%s must be a positive number" % k)
    for k in ("memory", "tmpfs_size"):
        if not isinstance(lim.get(k), str) or not SIZE_RE.fullmatch(lim[k]):
            raise PolicyInvalid("limits.%s must look like 512m" % k)
    checks = obj.get("checks")
    if not isinstance(checks, list) or not checks:
        raise PolicyInvalid("checks must be a non-empty list")
    seen = set()
    clean = []
    for c in checks:
        if not isinstance(c, dict) or not isinstance(c.get("id"), str) or not ID_RE.fullmatch(c["id"]):
            raise PolicyInvalid("a check has a missing or invalid id")
        if c["id"] in seen:
            raise PolicyInvalid("duplicate check id %s" % c["id"])
        seen.add(c["id"])
        argv = c.get("argv")
        if not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv):
            raise PolicyInvalid("check %s: argv must be a non-empty list of strings" % c["id"])
        env = c.get("env", {})
        if not isinstance(env, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in env.items()):
            raise PolicyInvalid("check %s: env must map strings to strings" % c["id"])
        when = c.get("applies_when", [])
        if not isinstance(when, list) or not all(isinstance(w, str) for w in when):
            raise PolicyInvalid("check %s: applies_when must be a list of strings" % c["id"])
        if not _positive(c.get("timeout_s")):
            raise PolicyInvalid("check %s: timeout_s must be a positive number" % c["id"])
        kind = c.get("kind", "verification")
        if kind not in KINDS:
            raise PolicyInvalid("check %s: kind must be one of %s" % (c["id"], ", ".join(KINDS)))
        clean.append({"id": c["id"], "argv": list(argv), "env": dict(env), "applies_when": list(when),
                      "timeout_s": c["timeout_s"], "kind": kind})
    out = dict(obj)
    out["checks"] = clean
    return out


def load(path):
    """Return (policy or None, sha256 of the file bytes or None, error text or None). Never raises."""
    try:
        raw = Path(path).read_bytes()
    except OSError as exc:
        return None, None, "cannot read the policy: %s" % exc
    sha = hashlib.sha256(raw).hexdigest()
    try:
        return validate(json.loads(raw.decode("utf-8"))), sha, None
    except (ValueError, UnicodeDecodeError) as exc:
        return None, sha, "the policy is not valid JSON: %s" % exc
    except PolicyInvalid as exc:
        return None, sha, str(exc)


def image_digest(policy: dict) -> str:
    """The pinned digest, as sha256:<hex>."""
    return policy["image"].split("@", 1)[1]


def globs_match(globs, path: str) -> bool:
    for g in globs:
        rx = re.escape(g).replace(r"\*\*", "\0").replace(r"\*", "[^/]*").replace(r"\?", "[^/]").replace("\0", ".*")
        if re.fullmatch(rx, path):
            return True
    return False


def applicable_ids(policy: dict, changed_paths, kind="verification"):
    return [c["id"] for c in policy["checks"] if c["kind"] == kind and any(globs_match(c["applies_when"], p) for p in changed_paths)]
