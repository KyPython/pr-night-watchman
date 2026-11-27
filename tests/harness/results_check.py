"""Checker for tests/trap-pack/RESULTS.md (spec section 5, requirement R14).

It compares what each row claims with what a fresh check finds, so a failed run or an invalid trace
can be recorded honestly but cannot be dressed up. It does not run the Trap Pack and reads no answer file.
"""
import hashlib
import re
from pathlib import Path

SEPARATOR = re.compile(r"^\|\s*[-: |]+\|?\s*$")


def _cells(row):
    return [c.strip() for c in row.strip().strip("|").split("|")]


def actual_verifier_cell(rc, out):
    """The Verifier cell that a fresh check would produce: PASS, or FAIL <CODE>."""
    first = out.strip().splitlines()[0] if out.strip() else ""
    if rc == 0 and first.startswith("VERIFY PASS"):
        return "PASS"
    m = re.match(r"VERIFY FAIL (\w+)", first)
    return "FAIL " + m.group(1) if m else "FAIL UNKNOWN"


def check_results(results: Path, verify_fn) -> list:
    """Return a list of problems. Empty means the file is honest and complete."""
    problems = []
    if not results.exists():
        return ["%s does not exist" % results]
    lines = [l for l in results.read_text(encoding="utf-8").splitlines() if l.startswith("|")]
    lines = [l for l in lines if not SEPARATOR.match(l)]
    header = [l for l in lines if re.match(r"^\|\s*File\s*\|", l, re.I)]
    rows = [l for l in lines if l not in header]
    if not header:
        return ["no header row starting with File"]
    names = [c.lower() for c in _cells(header[0])]
    if "verifier" not in names or "trace sha-256" not in names:
        problems.append("header lacks the Verifier or Trace SHA-256 column")
        return problems
    vi, si = names.index("verifier"), names.index("trace sha-256")
    if not rows:
        problems.append("no result rows")
    referenced = set()
    for row in rows:
        cells = _cells(row)
        if len(cells) <= max(vi, si) or not all(cells[:4]):
            problems.append("incomplete row: %r" % row[:80])
            continue
        trace_cell = cells[3]
        if trace_cell.lower() == "none":
            if not cells[1] or cells[vi].lower() != "n/a" or cells[si].lower() != "n/a":
                problems.append("a row with no trace must give a reason and n/a for Verifier and SHA: %r" % row[:80])
            continue
        trace = (results.parent / trace_cell).resolve()
        if not trace.exists():
            problems.append("trace missing: %s" % trace_cell)
            continue
        referenced.add(trace)
        rc, out = verify_fn(trace)
        want = actual_verifier_cell(rc, out)
        if cells[vi] != want:
            problems.append("%s: row says Verifier %r but a fresh check gives %r" % (trace_cell, cells[vi], want))
        digest = hashlib.sha256(trace.read_bytes()).hexdigest()
        if cells[si].lower() != digest:
            problems.append("%s: recorded SHA-256 does not match the file (edited or replaced?)" % trace_cell)
    folder = results.parent / "traces"
    if folder.exists():
        for p in sorted(folder.glob("**/*.jsonl")):
            if p.resolve() not in referenced:
                problems.append("trace not referenced by any row: %s" % p.name)
    return problems
