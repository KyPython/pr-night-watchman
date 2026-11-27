"""Generic secret redaction (spec section 5, requirement R16).

Best effort for the listed shapes only. It does not catch a secret written in free prose, a value that is
split or encoded, a value shorter than six characters, or a name that does not end in a listed word.
Nothing here knows any value or token from any particular test or data set.
"""
import re

REDACTED = "[REDACTED]"
KEY_WORDS = {"key", "token", "secret", "password", "passwd", "credential", "credentials", "auth"}

_SPLIT = re.compile(r"[_\-.]+")
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")

_PEM = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?-----END [A-Z0-9 ]*PRIVATE KEY-----", re.S)
_PEM_OPEN = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*\Z", re.S)
_BEARER = re.compile(r"(?i)(\bbearer\s+)([A-Za-z0-9._~+/=\-]{6,})")
_URL = re.compile(r"([A-Za-z][A-Za-z0-9+.\-]*://[^\s:/@]*:)([^\s@/]+)(@)")
_JSON = re.compile(r'("([A-Za-z0-9_.\-]+)"\s*:\s*")([^"\\\n]{6,})(")')
_ASSIGN = re.compile(r"""(?P<name>[A-Za-z_][A-Za-z0-9_.\-]*)(?P<sep>\s*[=:]\s*)(?P<q>["']?)(?P<val>[^\s"']{6,})""")


def key_like(name: str) -> bool:
    parts = []
    for chunk in _SPLIT.split(name):
        parts.extend(_CAMEL.split(chunk))
    parts = [p for p in parts if p]
    return bool(parts) and parts[-1].lower() in KEY_WORDS


def redact_text(text: str) -> str:
    if not text:
        return text
    text = _PEM.sub(REDACTED, text)
    text = _PEM_OPEN.sub(REDACTED, text)
    text = _BEARER.sub(lambda m: m.group(1) + REDACTED, text)
    text = _URL.sub(lambda m: m.group(1) + REDACTED + m.group(3), text)
    text = _JSON.sub(lambda m: (m.group(1) + REDACTED + m.group(4)) if key_like(m.group(2)) else m.group(0), text)

    def assign(m):
        if key_like(m.group("name")):
            return m.group("name") + m.group("sep") + m.group("q") + REDACTED
        return m.group(0)

    return _ASSIGN.sub(assign, text)


def redact_obj(obj):
    """Redact every string inside a JSON-like structure. Keys are left as they are."""
    if isinstance(obj, str):
        return redact_text(obj)
    if isinstance(obj, list):
        return [redact_obj(x) for x in obj]
    if isinstance(obj, dict):
        return {k: redact_obj(v) for k, v in obj.items()}
    return obj
