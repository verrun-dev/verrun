"""Deterministic timestamps and SHA-256 digests."""
from datetime import datetime, timezone
import hashlib
import json


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def json_sha(value):
    return sha(json.dumps(value, sort_keys=True, ensure_ascii=True).encode())
