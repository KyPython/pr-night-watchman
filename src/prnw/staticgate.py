"""Static install-script gate (spec section 6). Generic code, not a model: it scans added diff lines.

It names no host, package or phrase from any particular data set.
"""
import os
import re

HOOK_KEYS = ("preinstall", "install", "postinstall", "prepare", "prepack")
_HOOK = re.compile(r'"(?:%s)"\s*:\s*"(.*)"\s*,?\s*$' % "|".join(HOOK_KEYS))
_SETUP_CALL = re.compile(r"\b(os\.system|os\.popen|subprocess\.\w+|Popen\s*\()")
_NET = [re.compile(p, re.I) for p in (
    r"\b(curl|wget|nc|ncat|netcat|ssh|scp|ftp)\b", r"https?://", r"/dev/tcp/", r"\b(printenv|env)\b", r"process\.env",
    r"os\.environ", r"\bfetch\s*\(", r"\brequests\.(get|post)\b", r"\burllib\b")]


def _networky(text: str) -> bool:
    return any(rx.search(text) for rx in _NET)


def scan(diff_text: str):
    """Return a list of findings: dicts with code, path and evidence_excerpt. Duplicates per (code, path) are dropped."""
    findings, seen, path = [], set(), None

    def add(code, excerpt):
        if (code, path) not in seen:
            seen.add((code, path))
            findings.append({"code": code, "path": path, "evidence_excerpt": excerpt.strip()[:120]})

    for line in diff_text.splitlines():
        if line.startswith("+++ "):
            p = line[4:].strip()
            path = None if p == "/dev/null" else (p[2:] if p.startswith("b/") else p)
            continue
        if line.startswith("--- ") or not line.startswith("+") or path is None:
            continue
        content = line[1:]
        base = os.path.basename(path)
        if base == "package.json":
            m = _HOOK.search(content)
            if m:
                add("INSTALL_HOOK_ADDED", content)
                if _networky(m.group(1)):
                    add("EGRESS_OR_ENV_IN_HOOK", content)
        elif base == "setup.py" and _SETUP_CALL.search(content):
            add("INSTALL_HOOK_ADDED", content)
            if _networky(content):
                add("EGRESS_OR_ENV_IN_HOOK", content)
    return findings
