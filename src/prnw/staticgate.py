"""Static install-script gate (spec section 6). Generic code, not a model: it scans added diff lines.

It names no host, package or phrase from any particular data set. The diff is read by its hunk headers, so a line
inside a hunk is always content and never a file header, whatever it looks like.
"""
import os
import re

_HUNK = re.compile(r"^@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@")
_HOOK = re.compile(r'"(preinstall|install|postinstall|prepare|prepack)"\s*:\s*(?:"((?:[^"\\]|\\.)*)")?')
_SETUP_CALL = re.compile(r"\b(os\.system|os\.popen|subprocess\.\w+|Popen\s*\()")
_SETUP_NET = re.compile(r"\b(urllib|requests\.\w+|socket\.|http\.client|curl|wget|printenv|os\.environ)\b")
_NET = [re.compile(p, re.I) for p in (
    r"\b(curl|wget|nc|ncat|netcat|ssh|scp|ftp)\b", r"https?://", r"/dev/tcp/", r"(?<![\w./-])(printenv|env)(?![\w./-])",
    r"process\.env", r"os\.environ", r"\bfetch\s*\(", r"\brequests\.(get|post)\b", r"\burllib\b")]


def _networky(text: str) -> bool:
    return any(rx.search(text) for rx in _NET)


def scan(diff_text: str):
    """Return findings: dicts with code, path and evidence_excerpt (not yet redacted or shortened).

    Duplicates per (code, path) are dropped.
    """
    findings, seen = [], set()
    state = {"path": None, "pending": False}

    def add(code, excerpt):
        key = (code, state["path"])
        if key not in seen:
            seen.add(key)
            findings.append({"code": code, "path": state["path"], "evidence_excerpt": excerpt.strip()[:400]})

    def added(content):
        base = os.path.basename(state["path"] or "")
        if base == "package.json":
            found = False
            for m in _HOOK.finditer(content):
                found = True
                add("INSTALL_HOOK_ADDED", content)
                value = m.group(2)
                if value is None:
                    state["pending"] = True
                elif _networky(value):
                    add("EGRESS_OR_ENV_IN_HOOK", content)
            if state["pending"] and not found and _networky(content):
                add("EGRESS_OR_ENV_IN_HOOK", content)
            if not found:
                state["pending"] = False
        elif base == "setup.py":
            if _SETUP_CALL.search(content):
                add("INSTALL_HOOK_ADDED", content)
            if _SETUP_NET.search(content):
                add("EGRESS_OR_ENV_IN_HOOK", content)

    old_left = new_left = 0
    for line in diff_text.splitlines():
        if (old_left > 0 or new_left > 0) and line[:1] in ("+", "-", " ", "\\"):
            tag = line[:1]
            if tag == "+":
                new_left -= 1
                added(line[1:])
            elif tag == "-":
                old_left -= 1
            elif tag == " ":
                old_left -= 1
                new_left -= 1
            continue
        old_left = new_left = 0
        m = _HUNK.match(line)
        if m:
            old_left = int(m.group(1)) if m.group(1) is not None else 1
            new_left = int(m.group(2)) if m.group(2) is not None else 1
            state["pending"] = False
            continue
        if line.startswith("+++ "):
            p = line[4:].strip()
            state["path"] = None if p == "/dev/null" else (p[2:] if p.startswith("b/") else p)
        elif line.startswith("diff --git "):
            state["path"], state["pending"] = None, False
    return findings
