"""New tests that failed in GREEN before the tests were changed.

GREEN proves the tests it ran, not an earlier version of them. When the implementation writer answers a failed GREEN
by naming a test, the tests change and the code stays, so the first result still holds for that code. Only the
specification says whether the test or the code was wrong: this names the tests and judges nothing. It reads the
saved gates and calls, so a resumed task gives the same answer, and it adds nothing to the state.
"""
from . import call_budget
from .log_safety import redact_history
from .providers import redact

MESSAGE = 200  # characters shown of what a test said


def one_line(text):
    kept = "".join(c for c in str(text or "") if c.isprintable() or c.isspace())
    line = redact(" ".join(redact_history(kept).split()))
    return line if len(line) <= MESSAGE else line[:MESSAGE - 1] + "…"


def of(flow):
    """after_failure for a task that is running. Its own list of calls is refreshed only when a command ends."""
    if not any(gate.get("failure_details") and not gate.get("passed") for gate in flow.data.get("gates") or []):
        return []
    from .metrics import chronological_runs

    calls = chronological_runs(flow.state.directory, read_result=call_budget.read_call)
    return after_failure(flow.data, calls or flow.data.get("runs") or [])


def after_failure(data, calls):
    """Each such test once, in the order they failed: its name, what it said first, the report that answered it, and
    whether the code is still the code it failed on. Only the current attempt counts: a new scope approval clears the
    gates and marks every earlier call."""
    failed, prior = {}, set(data.get("prior_model_runs") or ())
    for gate in data.get("gates") or []:
        if not gate.get("passed"):
            failed.setdefault(gate.get("candidate"), []).extend(gate.get("failure_details") or [])
    calls = [call for call in calls if call.get("verdict") and call.get("artifact_directory") not in prior]
    reports = [(call.get("artifact") or {}).get("path") for call in calls]
    code = (((data.get("writer_reports") or {}).get("implementation") or {}).get("artifact") or {}).get("path")
    written = reports.index(code) if code in reports else len(calls)  # unknown is not the same code
    found = {}
    for at, (answer, after) in enumerate(zip(calls, calls[1:])):
        # Only an answer without a change goes straight to the test writer: a changed candidate is built first.
        if (answer["stage"], after["stage"]) != ("correct", "tests"):
            continue
        for item in failed.get((answer.get("binding") or {}).get("diff_hash"), ()):
            found.setdefault((item.get("suite"), item["test"]), {
                "test": one_line(item["test"]), "message": one_line(item.get("message")),
                "report": reports[at], "same_code": written < at})
    return list(found.values())


def what_changed(item):
    return "The tests changed while the code stayed the same" if item["same_code"] else "The tests were changed before GREEN passed"


def listed(names, limit=3):
    return ", ".join(names[:limit]) + (f" and {len(names) - limit} more" if len(names) > limit else "")
