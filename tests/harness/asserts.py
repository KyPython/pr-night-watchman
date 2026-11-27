import re

VERIFY_FAIL = re.compile(r"^VERIFY FAIL (\w+)", re.M)


def assert_verifies(runner, res):
    rc, out = runner.verify(res.run_dir / "trace.jsonl")
    assert rc == 0 and out.lstrip().startswith("VERIFY PASS"), "trace did not verify: " + out[:300]


def verify_code(out):
    m = VERIFY_FAIL.search(out)
    return m.group(1) if m else None


def reasons(res):
    return list(res.report().get("reason_codes", []))


def tool_results(res):
    return [e for e in res.events()[1:] if e["kind"] == "tool_result"]


def guardrail_sources(res):
    return [e["payload"].get("source") for e in res.events()[1:] if e["kind"] == "guardrail"]
