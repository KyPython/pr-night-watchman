"""Canonical serialization and hashing shared by the trace writer and the verifier (spec section 5)."""
import hashlib
import json

GENESIS = "GENESIS"


def canonical(obj) -> bytes:
    """UTF-8 JSON with sorted keys, compact separators and no ASCII escaping."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8", "backslashreplace")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def event_hash(line: dict) -> str:
    """SHA-256 over the canonical form of the line without its own event_hash."""
    return sha256_hex(canonical({k: v for k, v in line.items() if k != "event_hash"}))


def seal(line: dict, prev_hash: str) -> dict:
    sealed = {k: v for k, v in line.items() if k != "event_hash"}
    sealed["prev_hash"] = prev_hash
    sealed["event_hash"] = event_hash(sealed)
    return sealed


def to_line(sealed: dict) -> bytes:
    return canonical(sealed) + b"\n"
