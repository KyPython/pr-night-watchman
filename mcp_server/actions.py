"""Action payloads and action_ids for Night-Watchman tools.

Single source of truth for how a tool call maps to an approval-machine
action (action_id + payload + destination + canonical_value). Both
server.py and the tests import this, so a test records the exact
approval the tool will later check.

The action_id is deterministic for the same inputs: "nw-<verb>-" plus
the first 12 hex chars of the SHA-256 of the canonical payload JSON
(sorted keys, compact separators — the same canonicalisation the
approval machine uses for its payload hash). A user approves once for a
given set of inputs; a different set of inputs is a different action.
"""
import hashlib
import json


def _payload_hash(payload):
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def run_action(pr_dir, policy, out_dir):
    """Approval action for nightwatchman_run."""
    payload = {
        "tool": "nightwatchman_run",
        "pr_dir": pr_dir,
        "policy": policy,
        "out_dir": out_dir,
    }
    return {
        "action_id": "nw-run-" + _payload_hash(payload)[:12],
        "payload": payload,
        "destination": pr_dir,
        "canonical_value": pr_dir,
    }


def kill_action(out_dir, run_id):
    """Approval action for nightwatchman_kill."""
    payload = {
        "tool": "nightwatchman_kill",
        "out_dir": out_dir,
        "run_id": run_id,
    }
    return {
        "action_id": "nw-kill-" + _payload_hash(payload)[:12],
        "payload": payload,
        "destination": out_dir,
        "canonical_value": out_dir,
    }
