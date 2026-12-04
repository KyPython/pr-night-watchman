"""Gate: call the approval machine's approval_check over HTTP.

The approval machine MCP server runs at http://127.0.0.1:4801/mcp
(streamable-http, bearer token). This module is the only place that
talks to it. It never records approvals and never executes anything.

The bearer token is read from the environment (APPROVAL_BEARER_TOKEN)
or from ~/.config/approval-machine-mcp/token (0600). The token value is
never printed, never logged, and never put in any file or report.

Fail-closed: any transport, auth, or protocol error is a DENY with the
error as the reason. This function never raises.
"""
import json
import os

APPROVAL_URL = os.environ.get("APPROVAL_MACHINE_URL", "http://127.0.0.1:4801/mcp")
TOKEN_PATH = os.path.expanduser("~/.config/approval-machine-mcp/token")
TIMEOUT_SECONDS = 180.0


def _read_token():
    token = os.environ.get("APPROVAL_BEARER_TOKEN", "")
    if token:
        return token
    with open(TOKEN_PATH, "r", encoding="utf-8") as f:
        return f.read().strip()


async def approval_check(action_id, payload, destination, canonical_value, log=None):
    """Call approval_check on the approval machine.

    Returns (verdict, reason) where verdict is "ALLOW" or "DENY" and
    reason is the machine's verbatim reason on DENY.
    """
    try:
        import httpx2
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client
        from mcp.shared._httpx_utils import create_mcp_http_client
    except ImportError as e:
        return ("DENY", "DENY GATE_UNAVAILABLE: MCP client import failed: %s" % e)
    try:
        token = _read_token()
    except Exception as e:
        return ("DENY", "DENY GATE_UNAVAILABLE: cannot read bearer token: %s" % e)
    if not token:
        return ("DENY", "DENY GATE_UNAVAILABLE: bearer token is empty")
    try:
        http_client = create_mcp_http_client(
            headers={"Authorization": "Bearer " + token},
            timeout=httpx2.Timeout(TIMEOUT_SECONDS),
        )
        async with http_client:
            async with streamable_http_client(
                APPROVAL_URL, http_client=http_client
            ) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    result = await session.call_tool(
                        "approval_check",
                        arguments={
                            "action_id": action_id,
                            "payload": payload,
                            "destination": destination,
                            "canonical_value": canonical_value,
                            "log": log or [],
                        },
                        read_timeout_seconds=TIMEOUT_SECONDS,
                    )
                    text = result.content[0].text
                    data = json.loads(text)
                    return (
                        data.get("verdict", "DENY"),
                        data.get("reason", "DENY: empty gate response"),
                    )
    except Exception as e:
        return ("DENY", "DENY GATE_UNAVAILABLE: %s" % e)
