"""Read a task's last saved checkpoint without a task lock, a build or a report file."""
import re

from . import __version__, metrics
from .core import Blocked, INTERRUPTED, TRANSITIONS, require
from .rules import FINDING_PREFIXES, open_findings


def count(value):
    return value if type(value) is int and value >= 0 else None


def last_test_gate(gates):
    for gate in reversed(gates):
        if count(gate.get("tests")) is not None:
            return {key: count(gate.get(key)) for key in ("tests", "failures", "errors", "skipped")}


def finding_ids(registry):
    ids = []
    for phase in ("plan", "final"):
        for role, prefix in FINDING_PREFIXES.items():
            slot = registry.get(phase, {}).get(role, {})
            for item in open_findings(slot.get("entries", [])):
                key = item.get("id")
                if isinstance(key, str) and re.fullmatch(prefix + r"-[0-9]{3,}", key):
                    ids.append(f"{phase}/{key}")
    return ids


def snapshot(directory, task_id):
    """Project only known labels, identifiers and counts. Never copy notes, paths or provider text."""
    path = directory / "state.json"
    require(path.is_file() and not path.is_symlink(), "Debug report needs a regular saved state file")
    try:
        data = metrics.read_state(path)
        require(data.get("task_id") == task_id and re.fullmatch(r"F[0-9]{3,}", task_id), "State task ID mismatch")
        stage = data.get("stage")
        require(stage in TRANSITIONS or stage in INTERRUPTED, "Unknown stage in saved state")
        events, runs, gates = (data.get(key, []) for key in ("events", "runs", "gates"))
        require(all(isinstance(rows, list) and all(isinstance(row, dict) for row in rows)
                    for rows in (events, runs, gates)), "Invalid saved checkpoint records")
        stopped = stage in {"PAUSED", "FAILED", "BLOCKED"}
        event = next((e for e in reversed(events) if e.get("to") == stage), {})
        resume = data.get("resume_stage")
        verification = (data.get("refinement") or {}).get("verification")
        # A pause can precede collect_runs(). Count the same per-call records as the budget
        # and inspect only the latest one. Historical tasks may have just the stored list.
        results = sorted(folder / "result.json" for folder in directory.iterdir()
                         if not folder.is_symlink() and folder.is_dir()
                         and not (folder / "result.json").is_symlink() and (folder / "result.json").is_file())
        latest = metrics.read_state(results[-1]) if results else (runs[-1] if runs else {})
        engine = latest.get("engine")
        calls = len(results) if results else (len(runs) if "runs" in data else None)
        pipeline = data.get("pipeline")
        return {
            "task_id": task_id, "stage": stage,
            "version": __version__, "current_engine": metrics.engine_identity(),
            "last_call_engine": engine if isinstance(engine, str) and re.fullmatch("[0-9a-f]{12}", engine) else None,
            "pipeline": pipeline if pipeline in ("fast", "standard") else None,
            "verification": verification if verification in ("red", "green", "preserve") else None,
            "resume_stage": resume if stopped and resume in TRANSITIONS else None,
            "stop": metrics.stop_reason(event) if stopped else None,
            "pending_scope": bool(data.get("pending_scope")),
            "model_calls": calls,
            "corrections": count(data.get("corrections")),
            "recent_stages": [e["to"] for e in events[-8:]
                              if e.get("to") in TRANSITIONS or e.get("to") in INTERRUPTED],
            "last_test_gate": last_test_gate(gates),
            "open_findings": finding_ids(data.get("finding_registry", {})),
        }
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        raise Blocked("Cannot read the saved task checkpoint for diagnostics") from None


def lines(info):
    def show(value):
        return "unknown" if value is None else str(value)

    key = info["task_id"]
    yield f"{key} · {info['stage']} · saved checkpoint · {show(info['pipeline'])} / {show(info['verification'])}"
    yield f"Verrun {info['version']} · engine {info['current_engine']} · last call {show(info['last_call_engine'])}"
    yield f"Recorded model calls {show(info['model_calls'])} · corrections {show(info['corrections'])}"
    if info["recent_stages"]:
        yield "Recent stages · " + " → ".join(info["recent_stages"])
    if info["stop"]:
        yield f"Stop · {info['stop']} · resume stage {show(info['resume_stage'])}"
    gate = info["last_test_gate"]
    if gate:
        yield "Last test record · " + ", ".join(f"{show(value)} {name}" for name, value in gate.items())
    else:
        yield "No test counts recorded"
    if info["open_findings"]:
        yield "Open findings · " + ", ".join(info["open_findings"])
    if info["pending_scope"]:
        yield f"Review the requested scope · verrun approve {key}"
    else:
        yield f"Inspect task · verrun status {key}"
