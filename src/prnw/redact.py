"""Generic secret redaction (spec section 5, requirement R16).

Best effort for the listed shapes only. It does not catch a secret written in free prose, a value that is
split or encoded, a value shorter than six characters, or a name that does not end in a listed word.
Nothing here knows any value or token from any particular test or data set.

Every pattern is anchored so that it fails fast at positions inside a long run of ordinary characters.
Without that, a single long token in the input makes matching quadratic.
"""
import re

REDACTED = "[REDACTED]"
KEY_WORDS = {"key", "token", "secret", "password", "passwd", "credential", "credentials", "auth"}
MAX_CHARS = 2_000_000

_SPLIT = re.compile(r"[_\-.]+")
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")

_PEM_BEGIN = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")
_PEM_END = re.compile(r"-----END [A-Z0-9 ]*PRIVATE KEY-----")
_BEARER = re.compile(r"(?i)(?<![A-Za-z0-9_])(bearer\s+)([A-Za-z0-9._~+/=\-]{6,})")
_URL = re.compile(r"(?<![A-Za-z0-9+.\-])([A-Za-z][A-Za-z0-9+.\-]*://[^\s:/@]*:)([^\s@/]+)(@)")
_JSON = re.compile(r'("([A-Za-z0-9_.\-]+)"\s*:\s*")((?:[^"\\\n]|\\.){6,})(")')
_PYDICT = re.compile(r"('([A-Za-z0-9_.\-]+)'\s*:\s*')((?:[^'\\\n]|\\.){6,})(')")
_ASSIGN = re.compile(
    r"""(?<![A-Za-z0-9_.\-])(?P<name>[A-Za-z_][A-Za-z0-9_.\-]*)(?P<sep>\s*[=:]\s*)"""
    r"""(?:"(?P<dq>(?:[^"\\\n]|\\.){6,})"|'(?P<sq>(?:[^'\\\n]|\\.){6,})'|(?P<val>[^\s"']{6,}))""")


def key_like(name: str) -> bool:
    parts = []
    for chunk in _SPLIT.split(name):
        parts.extend(_CAMEL.split(chunk))
    parts = [p for p in parts if p]
    return bool(parts) and parts[-1].lower() in KEY_WORDS


def _pem(text: str) -> str:
    """Replace each private-key block. An unterminated block is redacted to the end of the text."""
    out, pos = [], 0
    while True:
        begin = _PEM_BEGIN.search(text, pos)
        if not begin:
            break
        end = _PEM_END.search(text, begin.end())
        out.append(text[pos:begin.start()])
        out.append(REDACTED)
        if not end:
            pos = len(text)
            break
        pos = end.end()
    out.append(text[pos:])
    return "".join(out)


def redact_text(text: str) -> str:
    if not text:
        return text
    if len(text) > MAX_CHARS:
        text = text[:MAX_CHARS] + " [TRUNCATED BEFORE REDACTION]"
    text = text.encode("utf-8", "backslashreplace").decode("utf-8")
    text = _pem(text)
    text = _BEARER.sub(lambda m: m.group(1) + REDACTED, text)
    text = _URL.sub(lambda m: m.group(1) + REDACTED + m.group(3), text)
    text = _JSON.sub(lambda m: (m.group(1) + REDACTED + m.group(4)) if key_like(m.group(2)) else m.group(0), text)
    text = _PYDICT.sub(lambda m: (m.group(1) + REDACTED + m.group(4)) if key_like(m.group(2)) else m.group(0), text)

    def assign(m):
        if not key_like(m.group("name")):
            return m.group(0)
        head = m.group("name") + m.group("sep")
        if m.group("dq") is not None:
            return head + '"' + REDACTED + '"'
        if m.group("sq") is not None:
            return head + "'" + REDACTED + "'"
        return head + REDACTED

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
