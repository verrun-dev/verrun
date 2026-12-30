"""Retain selected human-readable evidence in the original checkout, never prompts, logs or credentials."""
import re

from ..core import atomic_write, safe_path, sha
from ..log_safety import read_regular, redact_history
from ..provider_contract import redact
from .receipts import ERRORS


def document(home, name, text):
    clean = "".join(c for c in text if c.isprintable() or c in "\n\t\u00a0\u202f")
    # One logical line prevents whitespace from splitting credential-shaped strings.
    clean = redact_history(clean)
    clean = re.sub(r"(?im)^([ \t]*(?:proxy-)?authorization[ \t]*:)[^\n]*", r"\1 [redacted]", clean)
    joined = " ".join(clean.split())
    if redact(joined) != joined:
        clean = "[Withheld sensitive text]"
    path = safe_path(home, name + ".txt")
    atomic_write(path, clean.encode())
    return sha(clean.encode())


def collect(home, local, key, state):
    result = {}
    def copy(label, path, expected=None):
        try:
            source = safe_path(local, path)
            if not source.is_file() or source.stat().st_size > 1_000_000:
                return
            data = read_regular(source)
            if expected is not None and sha(data) != expected:
                return
            result[label] = document(home, f"{key}/{label}", data.decode())
        except ERRORS:
            return

    copy("Specification", f"tasks/{key}/SPEC.md", state.get("task_hash"))
    copy("Summary", f"{key}/SUMMARY.md")
    for title, meta in (("Plan", state.get("plan")), ("Review", state.get("final_review", {}).get("artifact"))):
        if isinstance(meta, dict) and meta.get("sha256") and isinstance(meta.get("path"), str):
            copy(title, f"{key}/{meta['path']}", meta["sha256"])
    return result
