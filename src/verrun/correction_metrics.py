"""Observations about counted corrections. Neither approval nor routing reads these fields."""
from collections import Counter
from contextlib import contextmanager
from enum import StrEnum
import math

from . import timing
from .rules import blocking_findings


class Reason(StrEnum):
    """Only events that open a correction round. Retrying a refused proposal opens no round."""
    REVIEW = "review_finding"
    GREEN = "green_failure"
    SYNTAX = "syntax"


def changed_files(flow):
    """The edited candidate that prompted the decision, before a writer sets any files aside."""
    groups = {"production": [], "test": [], "other": []}
    for path in sorted(flow.data["edits"]):
        kind = flow.cfg["file_rules"].category(path)
        groups.get(kind, groups["other"]).append(path)
    return groups


def finding_refs(data, review):
    """Detailed handoffs order IDs like the report. Older reviews list open IDs in registry order."""
    if not review:
        return []
    if ids := finding_ids(review.get("blocking_ids")):
        return [{"id": key, "origin": item.get("origin")}
                for key, item in zip(ids, blocking_findings(review))]
    origins = registry_origins(data.get("finding_registry"))
    return [{"id": key, "origin": origins.get(key)} for key in finding_ids(review.get("open_finding_ids"))]


def finding_ids(stored):
    """The engine saves finding IDs as a list of strings. A value of any other shape names no finding."""
    return stored if isinstance(stored, list) and all(isinstance(key, str) for key in stored) else []


def registry_origins(registry):
    """Origin per finding ID in the final registry. Stored state of an unknown shape gives no origin, never a stop."""
    slots = registry.get("final") if isinstance(registry, dict) else None
    origins = {}
    for slot in slots.values() if isinstance(slots, dict) else ():
        entries = slot.get("entries") if isinstance(slot, dict) else None
        for item in entries if isinstance(entries, list) else ():
            if isinstance(item, dict) and isinstance(item.get("id"), str):
                origins[item["id"]] = origin(item, slot.get("round"))
    return origins


def origin(item, current):
    """Carried over from an earlier round, or as the reviewer declared it. A round nobody recorded says neither."""
    first = item.get("first_round")
    if type(first) is not int or type(current) is not int:
        return None
    return "unresolved" if first < current else item.get("origin")


def failing_tests(failing, records, redact):
    """Keep distinct test identities, without diagnostics, commands or tracebacks."""
    details = failing or (item for record in records or [] for item in record.get("failure_details") or [])
    tests = {}
    for item in details:
        identity = {key: redact(str(item[key])) for key in ("suite", "test") if item.get(key)}
        if "test" in identity:
            tests[(identity.get("suite"), identity["test"])] = identity
    return list(tests.values())


def counters(flow):
    """Use the same started calls and active clock as the task. Waiting for a new budget is idle."""
    clock = flow.data.get("timing", {})
    seconds = clock.get("active_seconds")
    if seconds is not None and (active := clock.get("active")):
        seconds += timing.elapsed(active["since"], timing.monotonic())
    return {"calls": flow.calls_made(), "seconds": seconds}


def update(entry, current, *, finished):
    """Subtract the same starting counters after a resume. Old rounds have no starting counters."""
    start = entry.get("measurement_start")
    if not isinstance(start, dict):
        return
    # A partial measurement must not hide the exception that interrupted a task.
    calls, seconds = start.get("calls"), start.get("seconds")
    if type(calls) is int and 0 <= calls <= current["calls"]:
        entry["calls"] = current["calls"] - calls
    if (type(seconds) in (int, float) and current["seconds"] is not None
            and 0 <= seconds <= current["seconds"] and math.isfinite(seconds)):
        entry["seconds"] = round(current["seconds"] - seconds, 3)
    if finished:
        del entry["measurement_start"]


def start_round(flow, history, code, review, failing, records, redact):
    """The next counted correction closes the previous one at exactly the same instant."""
    start = counters(flow)
    if history:
        update(history[-1], start, finished=True)
    return {"reason_code": code, "finding_refs": finding_refs(flow.data, review),
            "changed_files": changed_files(flow), "failing_tests": failing_tests(failing, records, redact),
            "calls": 0, "seconds": 0.0 if start["seconds"] is not None else None, "measurement_start": start}


@contextmanager
def measure_advance(flow):
    """Checkpoint before the task timer saves, including on an interruption or a budget stop."""
    try:
        yield
    finally:
        history = flow.data.get("correction_history")
        if history and "measurement_start" in history[-1]:
            finished = flow.data["stage"] in {"FINAL_APPROVAL_REQUIRED", "COMPLETED", "CANCELLED"}
            update(history[-1], counters(flow), finished=finished)


def reason_counts(history):
    """Bounded totals, including rounds evicted by the three-entry history limit."""
    counts = Counter()
    for entry in history:
        if not isinstance(entry, dict):
            continue
        older = entry.get("earlier_reason_counts")
        if isinstance(older, dict):
            for code in Reason:
                count = older.get(code)
                if type(count) is int and count > 0:
                    counts[code] += count
        if (code := entry.get("reason_code")) in tuple(Reason):
            counts[code] += 1
    return counts
