"""Measurements of one task for comparing Verrun versions: time, model calls, tokens and changed files.

Read-only and computed from saved state alone. A value that was never recorded is None, never an estimate:
active time is not rebuilt from timestamps or from the sum of model calls. Outside the policy hash.
"""
from functools import cache
import hashlib
import json
from pathlib import Path

from .classification import CATEGORIES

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
    for path in sorted(CONTROLLER.glob("*.py")):
        digest.update(path.name.encode() + b"\0" + path.read_bytes() + b"\0")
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


def latest_quota(runs):
    """For each provider, the quota reported with its most recent call that reported one."""
    latest = {}
    for run in sorted(runs, key=lambda item: item.get("finished_at") or item.get("started_at") or ""):
        if isinstance(run.get("quota"), dict) and run.get("provider"):
            latest[run["provider"]] = {**run["quota"], "observed_at": run.get("finished_at") or run.get("started_at")}
    return latest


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


def benchmark(data, timing, found, rules, changes=None):
    """The measurements of one task as plain data, for report --json and the report's text.

    timing: the status view's reading of the task's clock. found: the candidate diff, or None.
    rules: the project's FileRules, which sort the changed files.
    """
    if changes is None:
        from .views import changes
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
        "tokens": tokens(runs),
        "tokens_by_role": tokens(runs, "role"),
        "files": files(found, changes, rules),
    }


def seconds_text(value):
    return "not measured" if value is None else f"{value:.1f} s"


def count_text(value):
    return "not measured" if value is None else f"{value:,}".replace(",", " ")


def benchmark_lines(result):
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
             f"test corrections {calls['test_corrections']}"]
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
    lines.append("- Changed files: not measured, no candidate yet" if found is None else
                 f"- Changed files{'' if found['verified'] else ' (not verified yet)'}: "
                 + ", ".join(f"{found[kind]} {kind}" for kind in FILE_KINDS))
    return lines


STATS_NOTE = ("A task delivered by hand is not recorded in the state, so a cancelled task is never counted "
              "as delivered.")
STOPS = ("BLOCKED", "PAUSED")
STAGE_COUNTS = {"COMPLETED": "completed", "BLOCKED": "blocked", "PAUSED": "paused", "CANCELLED": "cancelled"}


def known_sum(values):
    """The sum of the values somebody recorded; None when nobody recorded any."""
    known = [value for value in values if value is not None]
    return sum(known) if known else None


def output_of(record):
    usage = record.get("usage") or {}
    return next((found for path in TOKEN_FIELDS["output"] if (found := token_value(usage, path)) is not None), None)


def stats(local):
    """Totals over every task folder in local, from the saved state.json files alone.

    Read-only: no model, network, Git or lock. A value nobody recorded is None, with the number of calls or
    tasks it is missing for. An unreadable state file is listed in unreadable and skipped.
    """
    tasks = {"total": 0, "completed": 0, "completed_without_stop": 0, "blocked": 0, "paused": 0, "cancelled": 0,
             "other": 0}
    every_run, completed, unreadable = [], [], []
    corrections, test_corrections, active = [], [], []
    for path in sorted(Path(local).glob("*/state.json")):
        try:
            data = json.loads(path.read_text())
            if not isinstance(data, dict):
                raise ValueError("the file is not a JSON object")
        except (OSError, ValueError) as error:
            unreadable.append({"path": str(path), "error": str(error)})
            continue
        found = data.get("runs")
        runs = [record for record in found if isinstance(record, dict)] if isinstance(found, list) else []
        events = data.get("events")
        stopped = isinstance(events, list) and any(
            isinstance(event, dict) and event.get("to") in STOPS for event in events)
        stage = data.get("stage")
        kind = STAGE_COUNTS.get(stage, "other") if isinstance(stage, str) else "other"
        timing = data.get("timing")
        seconds = timing.get("active_seconds") if isinstance(timing, dict) else None
        seconds = seconds if isinstance(seconds, (int, float)) and not isinstance(seconds, bool) else None
        tasks["total"] += 1
        tasks[kind] += 1
        tasks["completed_without_stop"] += kind == "completed" and not stopped
        every_run += runs
        corrections.append(data.get("corrections") if type(data.get("corrections")) is int else None)
        test_corrections.append(data.get("red_corrections") if type(data.get("red_corrections")) is int else None)
        active.append(seconds)
        if kind == "completed":
            outputs = [output_of(record) for record in runs]
            completed.append({"task": str(data.get("task_id") or path.parent.name), "calls": len(runs),
                              "output_tokens": known_sum(outputs), "output_missing_calls": outputs.count(None),
                              "active_seconds": seconds})
    by_provider, by_role = tokens(every_run, "provider"), tokens(every_run, "role")
    for group in (by_provider, by_role):
        for item in group.values():
            item["missing_calls"] = item["calls"] - item["calls_with_usage"]
    total = {"calls": len(every_run), "calls_with_usage": sum(item["calls_with_usage"] for item in by_provider.values()),
             **{name: known_sum(item[name] for item in by_provider.values()) for name in TOKEN_FIELDS}}
    total["missing_calls"] = total["calls"] - total["calls_with_usage"]
    known_active = known_sum(active)
    return {
        "tasks": tasks,
        "calls": {"total": len(every_run), "failed": sum("failure" in record for record in every_run),
                  "corrections": known_sum(corrections), "corrections_missing_tasks": corrections.count(None),
                  "test_corrections": known_sum(test_corrections),
                  "test_corrections_missing_tasks": test_corrections.count(None)},
        "tokens": {"by_role": by_role, "by_provider": by_provider, "total": total},
        "time": {"active_seconds": None if known_active is None else round(known_active, 3),
                 "active_missing_tasks": active.count(None)},
        "completed": completed,
        "unreadable": unreadable,
        "note": STATS_NOTE,
    }


def missing_text(count, unit):
    return f" (not recorded for {count} {unit}{'' if count == 1 else 's'})" if count else ""


def stats_lines(result):
    """The totals as text lines: the same values as stats, with unknowns said in words."""
    tasks, calls, time, found = result["tasks"], result["calls"], result["time"], result["tokens"]
    lines = [f"Tasks: {tasks['total']} · completed {tasks['completed']} ({tasks['completed_without_stop']} "
             f"without a stop) · blocked {tasks['blocked']} · paused {tasks['paused']} · cancelled "
             f"{tasks['cancelled']} · other {tasks['other']}",
             f"Model calls: {calls['total']}, {calls['failed']} failed · corrections "
             f"{count_text(calls['corrections'])}{missing_text(calls['corrections_missing_tasks'], 'task')} · "
             f"test corrections {count_text(calls['test_corrections'])}"
             f"{missing_text(calls['test_corrections_missing_tasks'], 'task')}",
             f"Active time: {seconds_text(time['active_seconds'])}{missing_text(time['active_missing_tasks'], 'task')}"]
    for label, groups in (("Provider", found["by_provider"]), ("Role", found["by_role"])):
        lines += ["", f"| {label} | Calls with usage | Input | Output | of which thinking | Cache read | Cache write |",
                  "| --- | --- | ---: | ---: | ---: | ---: | ---: |"]
        lines += [f"| {name} | {item['calls_with_usage']} of {item['calls']} | "
                  + " | ".join(count_text(item[key]) for key in TOKEN_FIELDS) + " |"
                  for name, item in [*groups.items(), ("all", found["total"])]]
    if found["total"]["missing_calls"]:
        lines.append(f"Usage is not recorded for {found['total']['missing_calls']} of {found['total']['calls']} "
                     "calls, so those tokens are not counted.")
    lines.append("Cache reads are counted per call, not as unique tokens.")
    lines += ["", "Completed tasks:" if result["completed"] else "Completed tasks: none"]
    lines += [f"- {item['task']}: {item['calls']} calls · output tokens {count_text(item['output_tokens'])}"
              f"{missing_text(item['output_missing_calls'], 'call')} · active time "
              f"{seconds_text(item['active_seconds'])}" for item in result["completed"]]
    if result["unreadable"]:
        lines += ["", "Skipped, unreadable state files:"]
        lines += [f"- {item['path']}: {item['error']}" for item in result["unreadable"]]
    lines += ["", result["note"]]
    return lines
