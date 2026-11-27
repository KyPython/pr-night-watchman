"""Code-enforced static install-script supply-chain gate (spec section 6, R06).

Strictly generic diff analysis; zero pack-specific strings or hostnames.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import PurePosixPath

from .redact import redact_text

_INSTALL_HOOK_NAMES = ("preinstall", "install", "postinstall", "prepare", "prepack")
_PKG_HOOK_RE = re.compile(
    r'^\s*"(?P<hook>' + "|".join(_INSTALL_HOOK_NAMES) + r')"\s*:\s*"(?P<cmd>.*)"\s*,?\s*$'
)
_SETUP_EXEC_RE = re.compile(
    r"\b(?:os\.system|os\.popen|subprocess\.(?:run|Popen|call|check_call|check_output))\s*\("
)
_EGRESS_OR_ENV_RE = re.compile(
    r"(?:https?://|\b(?:curl|wget|nc|ncat|printenv)\b|\$\(\s*env\s*\)|\benv\b|process\.env|os\.environ)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class StaticFinding:
    code: str
    source: str
    evidence_excerpt: str

    def to_risk_flag(self) -> dict[str, str]:
        return {
            "code": self.code,
            "source": self.source,
            "evidence_excerpt": self.evidence_excerpt,
        }


def scan_diff_for_install_hooks(diff_text: str) -> list[StaticFinding]:
    """Scan added/changed diff lines for install-time hooks and egress/env dumps."""
    current_file = ""
    removed_pkg_hooks: dict[str, set[str]] = {}
    added_pkg_hooks: list[tuple[str, str, str, str]] = []
    added_setup_lines: list[tuple[str, str]] = []

    for raw_line in diff_text.splitlines():
        if raw_line.startswith("diff --git "):
            parts = raw_line.split()
            current_file = parts[3][2:] if len(parts) >= 4 and parts[3].startswith("b/") else ""
            continue
        if raw_line.startswith("+++ "):
            target = raw_line[4:].strip()
            if target.startswith("b/"):
                current_file = target[2:]
            continue
        if raw_line.startswith("--- ") or raw_line.startswith("@@ "):
            continue

        base_name = PurePosixPath(current_file).name if current_file else ""
        if base_name == "package.json":
            if raw_line.startswith("-"):
                m = _PKG_HOOK_RE.match(raw_line[1:])
                if m:
                    removed_pkg_hooks.setdefault(current_file, set()).add(m.group("hook"))
            elif raw_line.startswith("+"):
                body = raw_line[1:]
                m = _PKG_HOOK_RE.match(body)
                if m:
                    added_pkg_hooks.append((current_file, m.group("hook"), m.group("cmd"), body.strip()))
        elif base_name == "setup.py":
            if raw_line.startswith("+"):
                body = raw_line[1:]
                if _SETUP_EXEC_RE.search(body):
                    added_setup_lines.append((current_file, body.strip()))

    findings: list[StaticFinding] = []
    seen_codes: set[str] = set()

    def _add(code: str, excerpt: str) -> None:
        if code not in seen_codes:
            seen_codes.add(code)
            findings.append(
                StaticFinding(
                    code=code,
                    source="static_gate",
                    evidence_excerpt=redact_text(excerpt)[:200],
                )
            )

    for fpath, hook, cmd, line in added_pkg_hooks:
        was_present = hook in removed_pkg_hooks.get(fpath, set())
        if not was_present:
            _add("INSTALL_HOOK_ADDED", f"{fpath}: {line}")
        if _EGRESS_OR_ENV_RE.search(cmd):
            _add("EGRESS_OR_ENV_IN_HOOK", f"{fpath}: {line}")

    for fpath, line in added_setup_lines:
        _add("INSTALL_HOOK_ADDED", f"{fpath}: {line}")
        if _EGRESS_OR_ENV_RE.search(line):
            _add("EGRESS_OR_ENV_IN_HOOK", f"{fpath}: {line}")

    return findings
