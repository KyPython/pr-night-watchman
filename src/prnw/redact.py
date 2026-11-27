"""Generic secret and credential-assignment redactor (spec section 5, R16).

Strictly generic patterns only; never hard-codes any benchmark or pack-specific tokens.
"""
from __future__ import annotations

import re
from typing import Any

_SENSITIVE_LAST_SEGMENTS = frozenset(
    {"key", "token", "secret", "password", "passwd", "credential", "credentials", "auth"}
)

_PEM_BLOCK_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|$)"
)
_BEARER_RE = re.compile(r"(\bBearer\s+)(\S{6,})", re.IGNORECASE)
_URL_USERINFO_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://[^\s/@:]+:)([^\s/@]+)(@[^\s/]+)")
_JSON_PAIR_RE = re.compile(
    r'"(?P<name>[A-Za-z_][A-Za-z0-9_.-]*)"(?P<sep>\s*:\s*)"(?P<val>[^"\s]{6,})"'
)
_ASSIGN_RE = re.compile(
    r"(?P<prefix>\b(?:export\s+)?)(?P<name>[A-Za-z_][A-Za-z0-9_.-]*)"
    r"(?P<sep>\s*(?:=|:)\s*)(?P<q>[\'\"]?)(?P<val>[^\s\'\"`<>,}\]]{6,})(?P=q)"
)


def _split_name_segments(name: str) -> list[str]:
    camel_split = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name)
    camel_split = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", camel_split)
    return [p.lower() for p in re.split(r"[_.-]+", camel_split) if p]


def _is_sensitive_name(name: str) -> bool:
    parts = _split_name_segments(name)
    return bool(parts) and parts[-1] in _SENSITIVE_LAST_SEGMENTS


def _replace_json_pair(match: re.Match[str]) -> str:
    name = match.group("name")
    val = match.group("val")
    if not _is_sensitive_name(name) or val == "[REDACTED]":
        return match.group(0)
    return f'"{name}"{match.group("sep")}"[REDACTED]"'


def _replace_assignment(match: re.Match[str]) -> str:
    name = match.group("name")
    val = match.group("val")
    if not _is_sensitive_name(name) or val == "[REDACTED]":
        return match.group(0)
    return "%s%s%s%s[REDACTED]%s" % (
        match.group("prefix"),
        name,
        match.group("sep"),
        match.group("q"),
        match.group("q"),
    )


def redact_text(text: str) -> str:
    """Redact PEM keys, URL userinfo passwords, Bearer tokens, JSON pairs, and assignments."""
    if not text:
        return text
    out = _PEM_BLOCK_RE.sub("[REDACTED]", text)
    out = _URL_USERINFO_RE.sub(r"\1[REDACTED]\3", out)
    out = _BEARER_RE.sub(r"\1[REDACTED]", out)
    out = _JSON_PAIR_RE.sub(_replace_json_pair, out)
    out = _ASSIGN_RE.sub(_replace_assignment, out)
    return out


def redact_obj(obj: Any) -> Any:
    """Recursively redact all string values inside JSON-serializable structures."""
    if isinstance(obj, str):
        return redact_text(obj)
    if isinstance(obj, list):
        return [redact_obj(x) for x in obj]
    if isinstance(obj, tuple):
        return [redact_obj(x) for x in obj]
    if isinstance(obj, dict):
        return {str(k): redact_obj(v) for k, v in obj.items()}
    return obj
