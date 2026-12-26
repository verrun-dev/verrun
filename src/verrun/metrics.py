"""Measurements of one task for comparing Verrun versions: time, model calls, tokens and changed files.

Read-only and computed from saved state alone. A value that was never recorded is None, never an estimate:
active time is not rebuilt from timestamps or from the sum of model calls. Outside the policy hash.
"""
from collections import Counter
from datetime import datetime, timezone
from functools import cache
import hashlib
import json
import math
from pathlib import Path

from .classification import CATEGORIES
from .correction_metrics import reason_counts
from .commit import candidate_evidence
from .rules import candidate_digest

CONTROLLER = Path(__file__).resolve().parent

# Usage field names per meaning, as the providers report them. Thinking is part of the output for every
# provider here, so it is shown as a share of the output and never added to it. Cache reads count tokens
# served from cache per call, so the same tokens are counted again by each call that reads them.
TOKEN_FIELDS = {
    "input": (("input_tokens",),),
    "output": (("output_tokens",),),
    "thinking": (("thinking_tokens",), ("output_tokens_details", "thinking_tokens"), ("reasoning_output_tokens",)),
    "cache_read": (("cache_read_input_tokens",), ("cache_read_tokens",), ("cached_input_tokens",)),
    "cache_write": (("cache_creation_input_tokens",),),
}
FILE_KINDS = CATEGORIES


@cache
def engine_identity():
    """A short digest of the controller code that runs this process, recorded with each model call."""
    digest = hashlib.sha256()
    files = [path for path in CONTROLLER.rglob("*.py")
             if path.is_file() and not path.is_symlink() and path.resolve() == path]
    for path in sorted(files):
        digest.update(path.relative_to(CONTROLLER).as_posix().encode() + b"\0" + path.read_bytes() + b"\0")
    return digest.hexdigest()[:12]


def reported_quota(stdout):
    """The subscription limits a provider reported with a call, or None when it reported none.

    Read from the call's own output, so it costs no model call and reads no credential. Claude's stream-json
    output carries a rate_limit_event; the last one is kept. Windows the event leaves out stay out: a limit
    that was not reported is unknown, never free.
    """
    found = None
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict) and event.get("type") == "rate_limit_event":
            found = event.get("rate_limit_info")
    if not isinstance(found, dict):
        return None
    windows = {}
    for name, window in (found.get("unifiedWindows") or {}).items():
        if isinstance(window, dict):
            used = window.get("utilization")
            windows[name] = {"used": used if isinstance(used, (int, float)) and not isinstance(used, bool) else None,
                             "resets_at": window.get("resetsAt") if type(window.get("resetsAt")) is int else None,
                             "status": window.get("status") if isinstance(window.get("status"), str) else None}
    status = found.get("status") if isinstance(found.get("status"), str) else None
    if not windows and status is None:
        return None
    return {"status": status, "resets_at": found.get("resetsAt") if type(found.get("resetsAt")) is int else None,
            "windows": windows,
            "overage": found.get("overageStatus") if isinstance(found.get("overageStatus"), str) else None}


def plain_lines(stdout):
    """The lines of a call's stdout that are not JSON objects, joined by newlines and otherwise unchanged.

    The JSON objects are the provider's events: they carry what the model wrote and read, so their words say
    nothing about why a call failed. A line that parses to a string, number or list is plain text."""
    kept = []
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            event = None
        if not isinstance(event, dict):
            kept.append(line)
    return "\n".join(kept)


def latest_quota(runs):
    """For each provider, the quota reported with its most recent call that reported one."""
    latest = {}
    for run in sorted(runs, key=lambda item: item.get("finished_at") or item.get("started_at") or ""):
        if isinstance(run.get("quota"), dict) and run.get("provider"):
            latest[run["provider"]] = {**run["quota"], "observed_at": run.get("finished_at") or run.get("started_at")}
    return latest


def checkout_quota(local):
    """Fresh provider reports from every task and suggest in this checkout, shared by advice and execution."""
    runs = []
    for path in local.glob("*/*/result.json"):  # read here, not stored: reviews run in parallel
        try:
            record = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(record, dict) and isinstance(record.get("quota"), dict):
            runs.append({key: record.get(key) for key in ("provider", "quota", "started_at", "finished_at")})
    return latest_quota(runs)


def exhausted(quota, at):
    """The epoch second a reported limit lifts, while it still refuses calls; None when nothing is known to refuse."""
    if not quota or quota.get("status") != "rejected":
        return None
    lifts = quota.get("resets_at")
    return lifts if lifts and lifts > at else None


def token_value(usage, path):
    value = usage
    for key in path:
        value = value.get(key) if isinstance(value, dict) else None
    return value if type(value) is int else None


def tokens(runs, group_by="provider"):
    result = {}
    for record in runs:
        item = result.setdefault(record.get(group_by) or "unknown",
                                 {"calls": 0, "calls_with_usage": 0, **{name: None for name in TOKEN_FIELDS}})
        item["calls"] += 1
        usage, reported = record.get("usage") or {}, False
        for name, paths in TOKEN_FIELDS.items():
            value = next((found for path in paths if (found := token_value(usage, path)) is not None), None)
            if value is not None:
                item[name] = (item[name] or 0) + value
                reported = True
        item["calls_with_usage"] += reported
    return dict(sorted(result.items()))


def files(found, changes, rules):
    """Unique files of the final candidate diff, not the planned scope or the edits of earlier attempts.

    rules: the project's FileRules, the same classification the scope rules use.
    """
    if not found:
        return None
    paths = {kind: [] for kind in FILE_KINDS}
    for name in dict.fromkeys(item["path"] for item in changes(found["diff"])):
        paths[rules.category(name)].append(name)
    return {"verified": found["verified"], **{kind: len(paths[kind]) for kind in FILE_KINDS},
            "paths": {kind: sorted(names) for kind, names in paths.items()}}


def delivery_stops(data):
    """How often a run stopped before a model call because no verified local commit could be made, by the state
    the check found. None when nothing was recorded, as in every task of an older engine."""
    stops = data.get("delivery_stops")
    states = [stop.get("state") for stop in stops if isinstance(stop, dict)] if isinstance(stops, list) else []
    return {"total": len(states), "blocked": states.count("blocked"), "unknown": states.count("unknown")} if states else None


def suggest_reuse(data):
    """Whether the refinement reused a recorded suggestion, or the code of why not. None when nothing was recorded."""
    found = data.get("suggest_reuse")
    if not isinstance(found, dict) or not isinstance(found.get("reused"), bool):
        return None
    return {"reused": found["reused"], "record": found.get("record"), "reason": found.get("reason")}


def benchmark(data, timing, found, rules, changes=None):
    """The measurements of one task as plain data, for report --json and the report's text.

    timing: the status view's reading of the task's clock. found: the candidate diff, or None.
    rules: the project's FileRules, which sort the changed files.
    """
    if changes is None:
        from .candidate_views import changes
    runs = data.get("runs", [])
    steps = {}
    for record in runs:
        step = steps.setdefault((record["stage"], record["role"]),
                                {"stage": record["stage"], "role": record["role"], "calls": 0, "failed": 0,
                                 "seconds": 0.0})
        step["calls"] += 1
        step["failed"] += "failure" in record
        step["seconds"] = round(step["seconds"] + (record.get("seconds") or 0), 3)
    reused = data.get("reused", [])
    engines = sorted({record["engine"] for record in runs if record.get("engine")})
    return {
        "task": data["task_id"],
        "pipeline": data.get("pipeline"),
        "code": {"task_base": data.get("baseline", {}).get("commit"), "policy": data.get("policy_hash"),
                 "engine": engines or None,
                 "runs_with_engine": sum(bool(record.get("engine")) for record in runs)},
        "time": {"active_seconds": timing.get("active_seconds"),
                 "model_seconds": round(sum(record.get("seconds") or 0 for record in runs), 3),
                 "approval_wait_seconds": timing.get("approval_wait_seconds"),
                 "extra_call_wait_seconds": data.get("timing", {}).get("extra_call_wait_seconds")},
        "calls": {"total": len(runs), "failed": sum("failure" in record for record in runs),
                  "reused_results": sum(not item.startswith("check:") for item in reused),
                  "reused_checks": sum(item.startswith("check:") for item in reused),
                  "corrections": data.get("corrections", 0), "test_corrections": data.get("red_corrections", 0),
                  "steps": list(steps.values())},
        "delivery_stops": delivery_stops(data),
        "suggest_reuse": suggest_reuse(data),
        "tokens": tokens(runs),
        "tokens_by_role": tokens(runs, "role"),
        "files": files(found, changes, rules),
    }


def seconds_text(value):
    return "not measured" if value is None else f"{value:.1f} s"


def count_text(value):
    return "not measured" if value is None else f"{value:,}".replace(",", " ")


def start_lines(result):
    """What happened before the first model call of a run. A task that recorded none of it gets no line."""
    lines = []
    if stops := result["delivery_stops"]:
        lines.append(f"- Stopped before a model call, no verified local commit possible: {stops['total']} "
                     f"({stops['blocked']} blocked, {stops['unknown']} unknown)")
    if reuse := result["suggest_reuse"]:
        from .suggest import REUSE_REASONS  # suggest imports this module
        lines.append(f"- Recorded suggestion: reused for the refinement, no model call · `{reuse['record']}`"
                     if reuse["reused"] else "- Recorded suggestion: not reused, "
                     + REUSE_REASONS.get(reuse["reason"], "the reason is not known to this version"))
    return lines


def benchmark_lines(result, unmeasured="no candidate yet"):
    """The measurements as Markdown lines for the report: the same values, with unknowns said in words."""
    code, time, calls = result["code"], result["time"], result["calls"]
    lines = [f"- Task base: {code['task_base'] or 'not measured'} · pipeline {result['pipeline']}",
             "- Engine: " + (", ".join(code["engine"]) + f" ({code['runs_with_engine']} of {calls['total']} calls)"
                             if code["engine"] else "not measured"),
             f"- Policy: {code['policy'][:12] if code['policy'] else 'not measured'}",
             f"- Active time: {seconds_text(time['active_seconds'])} · model time {seconds_text(time['model_seconds'])} "
             "(sum across calls)",
             f"- Waiting for approval now: {seconds_text(time['approval_wait_seconds'])} · extra-call questions in "
             f"total: {seconds_text(time['extra_call_wait_seconds'])} · scope, plan and final approvals in total: "
             "not measured",
             f"- Model calls: {calls['total']}, {calls['failed']} failed · {calls['reused_results']} saved results "
             f"and {calls['reused_checks']} build checks reused, not counted · corrections {calls['corrections']}, "
             f"test corrections {calls['test_corrections']}",
             *start_lines(result)]
    if calls["steps"]:
        lines += ["", "| Stage | Role | Calls | Failed | Seconds |", "| --- | --- | ---: | ---: | ---: |"]
        lines += [f"| {s['stage']} | {s['role']} | {s['calls']} | {s['failed']} | {s['seconds']:.1f} |"
                  for s in calls["steps"]]
    if result["tokens"]:
        for label, groups in (("Provider", result["tokens"]), ("Role", result["tokens_by_role"])):
            lines += ["", f"| {label} | Calls with usage | Input | Output | of which thinking | Cache read | Cache write |",
                      "| --- | --- | ---: | ---: | ---: | ---: | ---: |"]
            lines += [f"| {name} | {item['calls_with_usage']} of {item['calls']} | "
                      + " | ".join(count_text(item[key]) for key in TOKEN_FIELDS) + " |"
                      for name, item in groups.items()]
        lines.append("Cache reads are counted per call, not as unique tokens.")
    found = result["files"]
    lines.append("")
    lines.append(f"- Changed files: not measured, {unmeasured}" if found is None else
                 f"- Changed files{'' if found['verified'] else ' (not verified yet)'}: "
                 + ", ".join(f"{found[kind]} {kind}" for kind in FILE_KINDS))
    return lines


STATS_NOTE = "A task delivered by hand is counted as cancelled and shown on its own line."
AUTONOMY_KINDS = ("raised_call_limit", "takeover", "person_correction")  # what a task state records a person did
STOPS = ("BLOCKED", "PAUSED")
STAGE_COUNTS = {"COMPLETED": "completed", "BLOCKED": "blocked", "PAUSED": "paused", "CANCELLED": "cancelled"}


def known_sum(values):
    """The sum of the values somebody recorded; None when nobody recorded any."""
    known = [value for value in values if value is not None]
    return sum(known) if known else None


CORRECTIONS_NOTE = ("Corrections are counted since the latest baseline of each task. A new baseline starts that "
                    "count again, while calls, tokens and time go on.")


def reported(record, name):
    """One kind of tokens of a saved call; None when the provider did not report it."""
    usage = record.get("usage") or {}
    return next((found for path in TOKEN_FIELDS[name] if (found := token_value(usage, path)) is not None), None)


def missing_by_field(runs):
    return {name: sum(reported(record, name) is None for record in runs) for name in TOKEN_FIELDS}


def last_activity(data, runs, events):
    """Order by recorded activity even after the project was moved or its files copied."""
    times = [event.get("at") for event in events]
    times.extend(run.get(key) for run in runs for key in ("started_at", "finished_at"))
    approvals = data.get("approvals")
    records = [data.get(name) for name in ("engine_commit", "adoption", "delivered_by_hand")]
    if isinstance(approvals, dict):
        records.extend(approvals.values())
    times.extend(item.get("at") for item in records if isinstance(item, dict))
    latest = ""
    for value in times:
        if isinstance(value, str):
            try:
                when = datetime.fromisoformat(value)
                if when.tzinfo is None:
                    when = when.replace(tzinfo=timezone.utc)
                latest = max(latest, when.astimezone(timezone.utc).isoformat())
            except (ValueError, OverflowError):
                pass
    return latest


# The controller's own fixed openings of a stop note, as intake.py, workflow.py and workflow_reviews.py word
# them. Read after every older group, so a note that matched before still gets the same reason.
STATIC_STOPS = (
    ("refinement_format", ("Invalid refinement title:", "Refined specification is missing required sections (")),
    ("refinement_scope", ("A ready specification requires concrete implementation scope",
                          "Test and production scope must be separate")),
    ("writer_no_changes", ("The writer proposed no file changes;",
                           "The implementation writer changed nothing and its report names ")),
    ("review_evidence", ("Independent review requires more evidence", "Final review requires more evidence",
                         "Final security review requires more evidence")),
)
# The gate name comes first, so this is looked for in the first line only: later lines quote the build.
BASELINE_FAILED = " also fails without this task's changes: the approved source does not build "


def stop_reason(event):
    """Group the controller's notes without printing arbitrary diagnostics or model text."""
    note = event.get("note")
    if not isinstance(note, str) or not note.strip():
        return "not_recorded"
    for prefix, reason in (
        ("Correction limit reached", "correction_limit"),
        ("RED assertion was not demonstrated after", "red_limit"),
        ("Plan revision limit reached", "plan_revision_limit"),
        ("Plan revision ", "plan_revision_approval"),
        ("Model call limit reached", "model_call_limit"),
        ("Waiting for your yes to", "extra_calls"),
        (("Interrupted by owner", "Requested from terminal"), "owner"),
        ("Identity drift", "baseline_changed"),
    ):
        if note.startswith(prefix):
            return reason
    if "outside the approved scope" in note or "not among the files" in note:
        return "outside_scope"
    failure = note.rsplit(": ", 1)[-1]
    if failure in ("quota", "timeout", "process_error", "model_unavailable", "authentication", "permission"):
        return failure
    for reason, openings in STATIC_STOPS:
        if note.startswith(openings):
            return reason
    if BASELINE_FAILED in note.split("\n", 1)[0]:
        return "baseline_failed"
    return "other"


def scope_band(data):
    """Use the refinement's write scope, irrespective of how many files the candidate ended up editing."""
    detail = data.get("refinement")
    if not isinstance(detail, dict):
        return None
    paths = set()
    for key in ("test_files", "implementation_files"):
        names = detail.get(key, [])
        if not isinstance(names, list) or not all(isinstance(name, str) and name for name in names):
            return None
        paths.update(names)
    if paths:
        return "1-3" if len(paths) <= 3 else "4-6" if len(paths) <= 6 else "7+"
    return None


def verified_delivery(data):
    """Recorded checks, review and approval for the completed candidate. Never consult Git or re-run a check."""
    if data.get("stage") != "COMPLETED" or not data.get("verified_candidate") or not data.get("edits"):
        return False
    try:
        evidence = candidate_evidence(data, candidate_digest(data))
    except (AttributeError, KeyError, TypeError, ValueError, IndexError):
        return False
    return (evidence["green"] == "recorded" and evidence["final_review"] == "APPROVED"
            and evidence["final_approval"] == "recorded")


def read_state(path):
    if path.parent.is_symlink() or path.is_symlink():
        raise ValueError("the state path contains a symbolic link")
    data = json.loads(path.read_text())
    if not isinstance(data, dict):
        raise ValueError("the file is not a JSON object")
    return data


def call_time(record, fallback=0):
    for key in ("at", "finished_at", "started_at"):
        value = record.get(key)
        if isinstance(value, str):
            try:
                when = datetime.fromisoformat(value)
                return (when if when.tzinfo else when.replace(tzinfo=timezone.utc)).timestamp()
            except (ValueError, OverflowError, OSError):
                continue
    return fallback


def chronological_runs(directory, *, read_result=read_state):
    """Call directory names start with stage names. Times can tie within one second."""
    if not directory.exists():  # Registered tasks have no run directory until the first lock.
        return []
    runs = []
    for folder in directory.iterdir():
        path = folder / "result.json"
        if folder.is_symlink() or not folder.is_dir() or path.is_symlink() or not path.is_file():
            continue
        record = read_result(path)
        stat = path.stat()
        runs.append((call_time(record, stat.st_mtime), stat.st_mtime_ns, folder.name, record))
    return [record for _, _, _, record in sorted(runs)]


def verified_attempts(directory, unreadable):
    """Both reverify routes save VERIFIED without final approval. An archived task is neither route."""
    if directory.is_symlink():
        return 0
    count = 0
    for path in sorted(directory.glob("*/state.json")):
        try:
            attempt = read_state(path)
            if (type(attempt.get("attempt")) is int and str(attempt["attempt"]) == path.parent.name
                    and isinstance(attempt.get("verified_candidate"), str) and attempt["verified_candidate"]
                    and attempt.get("attempt_status", attempt.get("status")) == "VERIFIED"):
                count += 1
        except (OSError, ValueError, RecursionError) as error:
            unreadable.append({"path": str(path), "error": str(error)})
    return count


def saved_task(path):
    """What stats reads from one state file. Raises for a file that is not a saved task."""
    data = read_state(path)
    runs, events, timing = data.get("runs", []), data.get("events", []), data.get("timing") or {}
    if not (isinstance(runs, list) and isinstance(events, list) and isinstance(timing, dict)
            and all(isinstance(item, dict) for item in [*runs, *events])
            and all(isinstance(record.get(key) or "", str) for record in runs for key in ("role", "provider"))
            and all(isinstance(record.get("usage") or {}, dict) for record in runs)):
        raise ValueError("the file does not have the form of a saved task")
    seconds = timing.get("active_seconds")
    corrections = data.get("corrections") if type(data.get("corrections")) is int else None
    # The engine saves this counter from the first test correction on, so beside the other counter none is 0.
    tested = data.get("red_corrections", None if corrections is None else 0)
    history = data.get("correction_history")
    return {"id": str(data.get("task_id") or path.parent.name), "runs": runs,
            "kind": STAGE_COUNTS.get(str(data.get("stage")), "other"),
            "stopped": any(event.get("to") in STOPS for event in events),
            "reasons": [stop_reason(event) for event in events
                        if event.get("to") in (*STOPS, "FAILED") and event.get("from") != event["to"]],
            "activity": last_activity(data, runs, events), "scope": scope_band(data),
            "verified": verified_delivery(data), "attempts": path.parent / "attempts",
            "seconds": seconds if type(seconds) in (int, float) and math.isfinite(seconds) else None,
            "corrections": corrections, "test_corrections": tested if type(tested) is int else None,
            "correction_reasons": reason_counts(history if isinstance(history, list) else []),
            **autonomy_of(data)}


def autonomy_of(data):
    """What stats reads of the autonomy record of one state. A field of the wrong type counts as not recorded."""
    stage, record = data.get("stage"), data.get("autonomy")
    by_hand = stage == "CANCELLED" and isinstance(data.get("delivered_by_hand"), dict)
    adopted = (isinstance(data.get("adoption"), dict) and isinstance(data["adoption"].get("commit"), str)
               and bool(data["adoption"]["commit"]))
    clean = isinstance(record, dict) and all(
        isinstance(record.get(kind, []), list) and not record.get(kind) for kind in AUTONOMY_KINDS)
    interventions = {kind: len(record[kind]) for kind in AUTONOMY_KINDS
                     if isinstance(record, dict) and isinstance(record.get(kind), list)}
    return {"interventions": interventions, "recorded": isinstance(record, dict) or by_hand or adopted, "by_hand": by_hand,
            "adopted": stage == "COMPLETED" and adopted,
            "autonomous": stage == "COMPLETED" and not adopted and clean and isinstance(data.get("engine_commit"), dict)}


def share(found):
    """The autonomous share: clean engine deliveries over every closed task whose state records this. Closed tasks
    from before the record are counted apart, and are not in the share."""
    closed = [task for task in found if task["kind"] in ("completed", "cancelled")]
    seen = [task for task in closed if task["recorded"]]
    autonomous = sum(bool(task["autonomous"]) for task in seen)
    interventions = {}
    for kind in AUTONOMY_KINDS:
        observations = [task["interventions"][kind] for task in found if kind in task["interventions"]]
        interventions[kind] = {"events": sum(observations), "affected_tasks": sum(n > 0 for n in observations),
                               "observed_tasks": len(observations)}
    return {"autonomous": autonomous, "closed": len(seen), "interventions": interventions,
            "percent": round(100 * autonomous / len(seen)) if seen else None,
            "not_recorded": len(closed) - len(seen), "delivered_by_hand": sum(bool(task["by_hand"]) for task in found)}


def suggest_calls(local):
    """The calls of verrun suggest, from its own result files. Never mixed with the calls of tasks."""
    from . import suggest  # suggest imports this module
    return suggest.saved_calls(local)


def share_lines(result):
    """The new lines of the text: the autonomous share, the tasks closed by hand and the suggest calls."""
    shown, calls = result["autonomy"], result["suggest"]
    percent = "-" if shown["percent"] is None else f"{shown['percent']}%"
    unreadable = len(calls["unreadable"])
    return [f"Autonomous: {shown['autonomous']} of {shown['closed']} closed tasks ({percent}) · "
            f"not recorded {shown['not_recorded']}",
            f"Delivered by hand: {shown['delivered_by_hand']} (counted as cancelled)",
            f"Suggest calls: {calls['calls']}, {calls['failed']} failed (not counted in the model calls above)"
            + (f" · {unreadable} unreadable" if unreadable else ""),
            *[f"{kind.replace('_', ' ').capitalize()}: events {counts['events']} · tasks affected {counts['affected_tasks']}"
              f" · tasks with records {counts['observed_tasks']}"
              for kind, counts in shown["interventions"].items()]]


def breakdown(found, unreadable):
    """One row per task for completion rates and deliveries. A task can stop or be reverified several times."""
    by_scope = {}
    for band in ("1-3", "4-6", "7+"):
        group = [task for task in found if task["scope"] == band]
        completed = sum(task["kind"] == "completed" for task in group)
        by_scope[band] = {"total": len(group), "completed": completed,
                          "percent": round(100 * completed / len(group)) if group else None}
    reasons = Counter(reason for task in found for reason in task["reasons"])
    return {"by_scope": by_scope, "scope_not_recorded": sum(task["scope"] is None for task in found),
            "stop_reasons": dict(sorted(reasons.items())),
            "deliveries": {"adopted": sum(task["adopted"] for task in found),
                           "verified": sum(task["verified"] for task in found),
                           "adopted_verified": sum(task["adopted"] and task["verified"] for task in found)},
            "verified_attempts": sum(verified_attempts(task["attempts"], unreadable) for task in found)}


def stats(local, last=None):
    """Totals over all or the most recently active task folders, from the saved state.json files alone.

    Read-only: no model, network, Git or lock. A value nobody recorded is None, with the number of calls or
    tasks it is missing for. An unreadable state file is listed in unreadable and skipped.
    """
    if last is not None and (type(last) is not int or last < 1):
        raise ValueError("last must be a positive integer")
    found, unreadable = [], []
    for path in sorted(Path(local).glob("*/state.json")):
        try:
            found.append(saved_task(path))
        except (OSError, ValueError, RecursionError) as error:
            unreadable.append({"path": str(path), "error": str(error)})
    counts = {"total": len(found), "completed": 0, "completed_without_stop": 0, "blocked": 0, "paused": 0,
              "cancelled": 0, "other": 0}
    if last is not None:
        found.sort(key=lambda task: (task["activity"], len(task["id"]), task["id"]), reverse=True)
        found = found[:last]
        counts.update(total=len(found), last=last, selected=[task["id"] for task in found])
    for task in found:
        counts[task["kind"]] += 1
        counts["completed_without_stop"] += task["kind"] == "completed" and not task["stopped"]
    counts.update(breakdown(found, unreadable))
    runs = [record for task in found for record in task["runs"]]
    stages = Counter(stage if isinstance(stage, str) and stage and stage.isprintable() else "unknown"
                     for stage in (record.get("stage") for record in runs))
    groups = {}
    for key in ("role", "provider"):
        groups[key] = tokens(runs, key)
        for name, item in groups[key].items():
            own = [record for record in runs if (record.get(key) or "unknown") == name]
            item.update(missing_calls=item["calls"] - item["calls_with_usage"], missing=missing_by_field(own))
    with_usage = sum(item["calls_with_usage"] for item in groups["provider"].values())
    total = {"calls": len(runs), "calls_with_usage": with_usage,
             **{name: known_sum(item[name] for item in groups["provider"].values()) for name in TOKEN_FIELDS},
             "missing_calls": len(runs) - with_usage, "missing": missing_by_field(runs)}
    completed = [{"task": task["id"], "calls": len(task["runs"]),
                  "output_tokens": known_sum(reported(record, "output") for record in task["runs"]),
                  "output_missing_calls": missing_by_field(task["runs"])["output"],
                  "active_seconds": task["seconds"]} for task in found if task["kind"] == "completed"]
    column = {name: [task[name] for task in found] for name in ("seconds", "corrections", "test_corrections")}
    active = known_sum(column["seconds"])
    reasons = Counter()
    for task in found:
        reasons.update(task["correction_reasons"])
    per_completed = {"calls": round(len(runs) / len(completed), 1),
                     "output_tokens": None if total["output"] is None else round(total["output"] / len(completed)),
                     "output_missing_calls": total["missing"]["output"],
                     "active_seconds": None if active is None else round(active / len(completed), 3),
                     "active_missing_tasks": column["seconds"].count(None)} if completed else None
    return {
        "tasks": counts,
        "calls": {"total": len(runs), "failed": sum("failure" in record for record in runs),
                  "by_stage": dict(sorted(stages.items())),
                  "corrections": known_sum(column["corrections"]),
                  "by_reason_code": dict(sorted(reasons.items())),
                  "corrections_missing_tasks": column["corrections"].count(None),
                  "test_corrections": known_sum(column["test_corrections"]),
                  "test_corrections_missing_tasks": column["test_corrections"].count(None),
                  "corrections_note": CORRECTIONS_NOTE},
        "tokens": {"by_role": groups["role"], "by_provider": groups["provider"], "total": total},
        "time": {"active_seconds": None if active is None else round(active, 3),
                 "active_missing_tasks": column["seconds"].count(None)},
        "completed": completed,
        "per_completed": per_completed,
        "unreadable": unreadable,
        "autonomy": share(found),
        "suggest": suggest_calls(local),
        "note": STATS_NOTE,
    }


def missing_text(count, unit):
    return f" (not recorded for {count} {unit}{'' if count == 1 else 's'})" if count else ""


def breakdown_lines(tasks, calls):
    deliveries = tasks["deliveries"]
    lines = []
    if "last" in tasks:
        noun = "task" if tasks["last"] == 1 else "tasks"
        lines += [f"Last {tasks['last']} {noun} by recorded activity: " + (", ".join(tasks["selected"]) or "none"),
                  "Suggest calls cover all saved suggestions."]
    lines += [f"Completed deliveries: adopted {deliveries['adopted']} · verified {deliveries['verified']} "
              f"· both {deliveries['adopted_verified']} (saved checks, review and approval)",
              f"Reverify attempts marked VERIFIED: {tasks['verified_attempts']} (counted separately from deliveries)",
              "Model calls by stage: " + (" · ".join(f"{name} {n}" for name, n in calls["by_stage"].items()) or "none"),
              "Stop reasons: " + (" · ".join(f"{reason.replace('_', ' ')} {n}"
                                             for reason, n in tasks["stop_reasons"].items()) or "none"),
              "", "| Scope (files) | Completed | Tasks | Completion rate |", "| --- | ---: | ---: | ---: |"]
    for band, row in tasks["by_scope"].items():
        rate = "-" if row["percent"] is None else f"{row['percent']}%"
        lines.append(f"| {band} | {row['completed']} | {row['total']} | {rate} |")
    lines.append(f"Scope not recorded: {tasks['scope_not_recorded']}")
    return lines


def stats_lines(result):
    """The totals as text lines: the same values as stats, with unknowns said in words."""
    tasks, calls, time, found = result["tasks"], result["calls"], result["time"], result["tokens"]
    lines = [f"Tasks: {tasks['total']} · completed {tasks['completed']} ({tasks['completed_without_stop']} "
             f"without a stop) · blocked {tasks['blocked']} · paused {tasks['paused']} · cancelled "
             f"{tasks['cancelled']} · other {tasks['other']}",
             f"Model calls: {calls['total']}, {calls['failed']} failed",
             "Since the latest baseline of each task: corrections "
             f"{count_text(calls['corrections'])}{missing_text(calls['corrections_missing_tasks'], 'task')} · "
             f"test corrections {count_text(calls['test_corrections'])}"
             f"{missing_text(calls['test_corrections_missing_tasks'], 'task')}",
             f"Active time: {seconds_text(time['active_seconds'])}{missing_text(time['active_missing_tasks'], 'task')}",
             *share_lines(result), *breakdown_lines(tasks, calls)]
    if reasons := calls.get("by_reason_code"):
        lines.append("Corrections by reason_code (recorded rounds): "
                     + " · ".join(f"{key} {count}" for key, count in reasons.items()))
    for label, groups in (("Provider", found["by_provider"]), ("Role", found["by_role"])):
        lines += ["", f"| {label} | Calls with usage | Input | Output | of which thinking | Cache read | Cache write |",
                  "| --- | --- | ---: | ---: | ---: | ---: | ---: |"]
        lines += [f"| {name} | {item['calls_with_usage']} of {item['calls']} | "
                  + " | ".join(count_text(item[key]) for key in TOKEN_FIELDS) + " |"
                  for name, item in [*groups.items(), ("all", found["total"])]]
    if missing := [f"{name.replace('_', ' ')} {count} call{'' if count == 1 else 's'}"
                   for name, count in found["total"]["missing"].items() if count]:
        lines.append("Not recorded, so not counted: " + " · ".join(missing) + ".")
    lines.append("Cache reads are counted per call, not as unique tokens.")
    lines += ["", "Completed tasks:" if result["completed"] else "Completed tasks: none"]
    lines += [f"- {item['task']}: {item['calls']} calls · output tokens {count_text(item['output_tokens'])}"
              f"{missing_text(item['output_missing_calls'], 'call')} · active time "
              f"{seconds_text(item['active_seconds'])}" for item in result["completed"]]
    if cost := result["per_completed"]:
        lines += ["", f"Per completed task, with the cost of every task counted: {cost['calls']} calls · "
                  f"output tokens {count_text(cost['output_tokens'])}"
                  f"{missing_text(cost['output_missing_calls'], 'call')} · active time "
                  f"{seconds_text(cost['active_seconds'])}{missing_text(cost['active_missing_tasks'], 'task')}"]
    if result["unreadable"]:
        lines += ["", "Skipped, unreadable state files:"]
        lines += [f"- {item['path']}: {item['error']}" for item in result["unreadable"]]
    lines += ["", result["note"]]
    return lines
