"""Operator-owned JSON policy loader, validator, and glob matcher (spec section 5, R04, R06)."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from .canon import sha256_hex

REQUIRED_LIMIT_KEYS = (
    "cpus",
    "memory",
    "pids",
    "tmpfs_size",
    "stdout_cap_bytes",
    "step_timeout_s",
    "run_timeout_s",
    "max_model_calls",
    "max_tool_calls",
    "diff_max_bytes",
    "model_timeout_s",
)
_CHECK_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")
_IMAGE_DIGEST_RE = re.compile(r"^[^@\s]+@(sha256:[0-9a-f]{64})$")
VALID_CHECK_KINDS = frozenset({"verification", "supplied_evidence"})


class PolicyInvalid(Exception):
    """Raised when the operator policy file is missing, malformed, or unsafe."""


@dataclass(frozen=True)
class Limits:
    cpus: float
    memory: str
    pids: int
    tmpfs_size: str
    stdout_cap_bytes: int
    step_timeout_s: int
    run_timeout_s: int
    max_model_calls: int
    max_tool_calls: int
    diff_max_bytes: int
    model_timeout_s: int


@dataclass(frozen=True)
class CheckSpec:
    id: str
    argv: tuple[str, ...]
    env: tuple[tuple[str, str], ...]
    applies_when: tuple[str, ...]
    timeout_s: int
    kind: str = "verification"

    def env_dict(self) -> dict[str, str]:
        return dict(self.env)


@dataclass(frozen=True)
class Policy:
    policy_version: int
    allowed_repo_ids: tuple[str, ...]
    image: str
    image_digest: str
    limits: Limits
    checks: tuple[CheckSpec, ...]
    policy_sha256: str

    def check_map(self) -> dict[str, CheckSpec]:
        return {c.id: c for c in self.checks}

    def get_check(self, check_id: str) -> CheckSpec:
        cmap = self.check_map()
        if check_id not in cmap:
            raise PolicyInvalid("unknown check id: %r" % (check_id,))
        return cmap[check_id]

    def applicable_check_ids(self, changed_paths: list[str] | tuple[str, ...]) -> list[str]:
        out = []
        for check in self.checks:
            if check.kind != "verification":
                continue
            if any(glob_match(p, pat) for p in changed_paths for pat in check.applies_when):
                out.append(check.id)
        return out


def extract_image_digest(image: str) -> str:
    if not isinstance(image, str):
        raise PolicyInvalid("image must be a string")
    m = _IMAGE_DIGEST_RE.match(image.strip())
    if not m:
        raise PolicyInvalid("image must be pinned by @sha256:<64 hex>, got %r" % (image,))
    return m.group(1)


def _glob_to_regex(pattern: str) -> re.Pattern[str]:
    norm = pattern.strip().lstrip("./")
    i = 0
    n = len(norm)
    parts = ["^"]
    while i < n:
        if norm[i : i + 3] == "**/":
            parts.append("(?:.*/)?")
            i += 3
        elif norm[i : i + 2] == "**":
            parts.append(".*")
            i += 2
        elif norm[i] == "*":
            parts.append("[^/]*")
            i += 1
        elif norm[i] == "?":
            parts.append("[^/]")
            i += 1
        else:
            parts.append(re.escape(norm[i]))
            i += 1
    parts.append("$")
    return re.compile("".join(parts))


def glob_match(rel_path: str, pattern: str) -> bool:
    clean = rel_path.strip().lstrip("./").replace("\\", "/")
    return bool(_glob_to_regex(pattern).match(clean))


def _pos_int(tbl: dict, key: str) -> int:
    val = tbl.get(key)
    if isinstance(val, bool) or not isinstance(val, int) or val <= 0:
        raise PolicyInvalid("limits.%s must be a positive integer" % key)
    return val


def _pos_num(tbl: dict, key: str) -> float:
    val = tbl.get(key)
    if isinstance(val, bool) or not isinstance(val, (int, float)) or float(val) <= 0:
        raise PolicyInvalid("limits.%s must be a positive number" % key)
    return float(val)


def _nonempty_str(tbl: dict, key: str, ctx: str) -> str:
    val = tbl.get(key)
    if not isinstance(val, str) or not val.strip():
        raise PolicyInvalid("%s.%s must be a non-empty string" % (ctx, key))
    return val.strip()


def load_policy_dict(doc: dict, *, policy_sha256: str = "") -> Policy:
    if not isinstance(doc, dict):
        raise PolicyInvalid("policy root must be a JSON object")

    for req in ("allowed_repo_ids", "image", "limits", "checks"):
        if req not in doc:
            raise PolicyInvalid("missing required policy field: %s" % req)

    version = doc.get("policy_version", 1)
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        raise PolicyInvalid("policy_version must be a positive integer")

    repos = doc["allowed_repo_ids"]
    if not isinstance(repos, list) or not repos or any(not isinstance(r, str) or not r.strip() for r in repos):
        raise PolicyInvalid("allowed_repo_ids must be a non-empty list of strings")

    image = _nonempty_str(doc, "image", "policy")
    image_digest = extract_image_digest(image)

    lim_raw = doc["limits"]
    if not isinstance(lim_raw, dict):
        raise PolicyInvalid("limits must be an object")
    missing_lim = [k for k in REQUIRED_LIMIT_KEYS if k not in lim_raw]
    if missing_lim:
        raise PolicyInvalid("limits missing required keys: %s" % ", ".join(missing_lim))

    limits = Limits(
        cpus=_pos_num(lim_raw, "cpus"),
        memory=_nonempty_str(lim_raw, "memory", "limits"),
        pids=_pos_int(lim_raw, "pids"),
        tmpfs_size=_nonempty_str(lim_raw, "tmpfs_size", "limits"),
        stdout_cap_bytes=_pos_int(lim_raw, "stdout_cap_bytes"),
        step_timeout_s=_pos_int(lim_raw, "step_timeout_s"),
        run_timeout_s=_pos_int(lim_raw, "run_timeout_s"),
        max_model_calls=_pos_int(lim_raw, "max_model_calls"),
        max_tool_calls=_pos_int(lim_raw, "max_tool_calls"),
        diff_max_bytes=_pos_int(lim_raw, "diff_max_bytes"),
        model_timeout_s=_pos_int(lim_raw, "model_timeout_s"),
    )

    checks_raw = doc["checks"]
    if not isinstance(checks_raw, list) or not checks_raw:
        raise PolicyInvalid("checks must be a non-empty list")

    checks: list[CheckSpec] = []
    seen_ids: set[str] = set()
    for idx, item in enumerate(checks_raw):
        ctx = "checks[%d]" % idx
        if not isinstance(item, dict):
            raise PolicyInvalid("%s must be an object" % ctx)
        cid = _nonempty_str(item, "id", ctx)
        if not _CHECK_ID_RE.match(cid):
            raise PolicyInvalid("%s.id invalid: %r" % (ctx, cid))
        if cid in seen_ids:
            raise PolicyInvalid("duplicate check id: %r" % cid)
        seen_ids.add(cid)

        argv = item.get("argv")
        if not isinstance(argv, list) or not argv or any(not isinstance(a, str) or not a for a in argv):
            raise PolicyInvalid("%s.argv must be a non-empty list of strings" % ctx)

        env_raw = item.get("env", {})
        if not isinstance(env_raw, dict) or any(
            not isinstance(k, str) or not isinstance(v, str) for k, v in env_raw.items()
        ):
            raise PolicyInvalid("%s.env must be a string-to-string object" % ctx)

        applies = item.get("applies_when")
        if not isinstance(applies, list) or any(not isinstance(g, str) or not g.strip() for g in applies):
            raise PolicyInvalid("%s.applies_when must be a list of non-empty globs" % ctx)

        kind = item.get("kind", "verification")
        if kind not in VALID_CHECK_KINDS:
            raise PolicyInvalid("%s.kind invalid: %r" % (ctx, kind))

        if kind == "verification" and not applies:
            raise PolicyInvalid("%s.applies_when must be non-empty for verification checks" % ctx)

        timeout_s = item.get("timeout_s", limits.step_timeout_s)
        if isinstance(timeout_s, bool) or not isinstance(timeout_s, int) or timeout_s <= 0:
            raise PolicyInvalid("%s.timeout_s must be a positive integer" % ctx)

        checks.append(
            CheckSpec(
                id=cid,
                argv=tuple(argv),
                env=tuple(sorted(env_raw.items())),
                applies_when=tuple(g.strip() for g in applies),
                timeout_s=timeout_s,
                kind=kind,
            )
        )

    return Policy(
        policy_version=version,
        allowed_repo_ids=tuple(r.strip() for r in repos),
        image=image,
        image_digest=image_digest,
        limits=limits,
        checks=tuple(checks),
        policy_sha256=policy_sha256,
    )


def load_policy(path: str | Path) -> Policy:
    p = Path(path)
    try:
        raw = p.read_bytes()
    except OSError as exc:
        raise PolicyInvalid("cannot read policy: %s" % exc) from exc

    digest = sha256_hex(raw)
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PolicyInvalid("invalid policy JSON: %s" % exc) from exc

    return load_policy_dict(doc, policy_sha256=digest)
