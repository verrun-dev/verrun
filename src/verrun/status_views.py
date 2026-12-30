"""Format task status, stop blocks and task lists from the supplied data.

The controller and views.status decide what happened and which action comes next.
Rendering the same information for a terminal needs no workflow or project files.
"""
from datetime import datetime, timezone

from . import ui
from .cli import cli
from .display import effort_text
from .progress import BOLD_CYAN, BOLD_RED, BOLD_YELLOW, RESET, printable


def when(stamp):
    return stamp[:16].replace("T", " ") + " UTC" if stamp else ""


def epoch(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


QUOTA_WINDOWS = {"five_hour": "5 h", "seven_day": "7 days"}


def quota_text(provider, quota):
    """One provider's limits as its last call reported them, and when: an old figure is shown as old."""
    parts = []
    for name, window in quota.get("windows", {}).items():
        used = window.get("used")
        text = QUOTA_WINDOWS.get(name, name.replace("_", " ")) + (f" {used:.0%} used" if used is not None else " usage unknown")
        if window.get("resets_at"):
            text += f", resets {epoch(window['resets_at'])}"
        parts.append(text)
    if quota.get("status") not in (None, "allowed"):
        parts.append(f"status {quota['status']}")
    if quota.get("overage") == "rejected":
        parts.append("extra usage off")
    return f"{provider}: {' · '.join(parts) or 'reported, without figures'} (from its call at {when(quota.get('observed_at'))})"


def baseline_text(changes):
    if changes["action"] == "inspect":
        return "Could not compare the saved baseline. Check the checkout and specification."
    reasons = [label for key, label in (("source_changed", "source"), ("specification_changed", "specification"),
                                       ("policy_changed", "Verrun rules")) if changes[key]]
    summary = "Changed: " + ", ".join(reasons) if reasons else "The saved baseline is marked stale"
    count = changes["affected_files"]
    if count is None:
        return summary + ". No saved refinement."
    if changes["scope_rejected"]:
        return summary + ". The current rules exclude part of the saved scope."
    if count:
        return summary + f". {count} file{'s' if count != 1 else ''} used by the refinement changed."
    return summary + ". Files used by the refinement are unchanged."


def tests_first_text(shown):
    """The result of the new tests before implementation in one line for status and report."""
    def plain(text):
        return "".join(c if c.isprintable() else "?" for c in str(text))

    outcome = shown.get("outcome")
    if outcome == "passed":
        text = f"passed ({shown.get('tests')} tests)"
    elif outcome == "failed" and shown.get("reason"):
        text = "optional preview · " + plain(shown["reason"])
    elif outcome == "failed":
        names = [plain(name) for name in shown.get("not_passed") or []]
        if names:
            text = "failed: " + ", ".join(names[:10]) + (f" and {len(names) - 10} more" if len(names) > 10 else "")
        else:
            text = "failed: no test report" if shown.get("no_report") else "failed: see evidence"
    else:
        text = "not run: " + plain(shown.get("reason") or "no reason recorded")
    return text + (" (before the test correction)" if shown.get("stale") else "")


def rows(pairs, minimum=0, tints=None):
    """Label and value lines with the values aligned; continuation values go under the first.
    tints: a colour for the labels it names, put round the label before the padding."""
    width = max(minimum, *(len(label) for label, _ in pairs))
    lines = []
    for label, value in pairs:
        first, *rest = value if isinstance(value, list) else [value]
        shown = label.ljust(width)
        if tints and label in tints:
            shown = tints[label] + label + RESET + " " * (width - len(label))
        lines.append(f"  {shown}  {first}")
        lines += [f"  {' ' * width}  {item}" for item in rest]
    return lines


def duration(seconds):
    hours, rest = divmod(round(seconds), 3600)
    minutes, seconds = divmod(rest, 60)
    if hours:
        return f"{hours}h {minutes:02}m {seconds:02}s"
    return f"{minutes}m {seconds:02}s" if minutes else f"{seconds}s"


def timing_rows(timing):
    activity = timing["activity"]
    if activity == "waiting_for_approval":
        activity = f"Waiting for approval · {timing['approval']}"
        if timing["approval_wait_seconds"] is not None:
            activity += f" · {duration(timing['approval_wait_seconds'])} waiting"
    elif activity == "idle":
        activity = "Idle at the saved checkpoint"
    else:
        activity = activity.capitalize()
    active = timing["active_seconds"]
    recorded = "active time not recorded" if active is None else f"{duration(active)} active"
    models = f"{duration(timing['model_seconds'])} in recorded model calls (sum across roles)"
    return [("Activity", activity), ("Time", f"{recorded} · {models}")]


def stop_block_text(block, colour=False):
    """Keep the explanatory text plain and highlight only the labelled actions."""
    width = len(block[0][0]) + 2
    lines = []
    for label, sentences, commands, tone in block:
        items = [(text, False) for text in sentences] + [(text, True) for text in commands]
        for index, (text, is_command) in enumerate(items):
            head = (" " * width if index else (tone + label + RESET if colour else label) + " " * (width - len(label)))
            lines.append(head + (BOLD_CYAN + ui.single_line(text) + RESET if colour and is_command else text))
    return "\n".join(lines)


def step_commands(step):
    """Only the final resume needs a number from the owner. Setup may precede it."""
    commands = list(step["commands"])
    if step.get("requires_limit") and commands:
        commands[-1] = "Type " + commands[-1]
    return commands


def _cache_accounting(provider, runs):
    """Describe whether cached tokens are counted separately from or included in input_tokens."""
    fields = {name for run in runs if isinstance(run.get("usage"), dict) for name in run["usage"]}
    if provider == "claude" or fields & {"cache_read_input_tokens", "cache_creation_input_tokens"}:
        return "separate_from_input"
    if provider == "codex" or "cached_input_tokens" in fields:
        return "included_in_input"
    return "none"


def provider_token_summary(runs, totals):
    """Enrich metrics.tokens(runs) with cache accounting semantics and missing-measurement counts."""
    by_provider = {}
    for record in runs or ():
        name = record.get("provider") or "unknown"
        by_provider.setdefault(name, []).append(record)
    summary = {}
    for provider, values in (totals or {}).items():
        group = by_provider.get(provider, ())
        calls = values["calls"]
        reported = values["calls_with_usage"]
        summary[provider] = {
            **values,
            "calls_without_usage": max(0, calls - reported),
            "cache_accounting": _cache_accounting(provider, group),
        }
    return summary


def token_usage_lines(token_usage):
    """Format per-provider token usage, explicitly marking cache accounting and missing reports."""
    lines = []
    for provider, item in sorted((token_usage or {}).items()):
        calls = item.get("calls", 0)
        reported = item.get("calls_with_usage", 0)
        missing = item.get("calls_without_usage", max(0, calls - reported))
        if not reported:
            noun = "call" if calls == 1 else "calls"
            lines.append(f"{provider}: unreported ({calls} {noun} without token data)")
            continue
        parts = []
        if item.get("input") is not None:
            parts.append(f"in {item['input']:,}")
        if item.get("output") is not None:
            parts.append(f"out {item['output']:,}")
        cache_read = item.get("cache_read")
        cache_write = item.get("cache_write")
        accounting = item.get("cache_accounting")
        if accounting == "separate_from_input":
            cache_bits = []
            if cache_read is not None:
                cache_bits.append(f"read {cache_read:,}")
            if cache_write is not None:
                cache_bits.append(f"write {cache_write:,}")
            if cache_bits:
                parts.append(f"cache {'/'.join(cache_bits)} (separate from input)")
            else:
                parts.append("cache separate from input")
        elif accounting == "included_in_input":
            if cache_read is not None:
                parts.append(f"cached {cache_read:,} (included in input)")
            else:
                parts.append("cache included in input")
        elif cache_read is not None:
            parts.append(f"cache read {cache_read:,}")
        if missing:
            parts.append(f"{missing}/{calls} calls without token data")
        lines.append(f"{provider}: {' · '.join(parts)}")
    return lines


def status_text(info, detail=None, *, full=False, colour=False):
    """The status block. `full` adds the approved scope, `detail` the identities behind --verbose.
    colour: the labels Stopped and Next in the colour of STOPPED and NEXT of the stop block."""
    path = ui.path if colour else str
    pairs = [("Status", ui.stage(info["status"], info["stage"]) if colour else info["status"]),
             *timing_rows(info["timing"])]
    facts = [info["pipeline"],
             *(value for value in (info["kind"], info["priority"]) if value),
             "reviews by separate providers" if info["review_independence"] == "provider"
             else "reviews in separate sessions"]
    pairs.append(("Pipeline", " · ".join(facts)))
    if full and info["scope"]:
        scope = info["scope"]
        pairs.append(("Scope", [f"tests: {', '.join(map(path, scope['test_files'])) or 'none'}",
                                f"implementation: {', '.join(map(path, scope['implementation_files'])) or 'none'}",
                                f"risk {scope['risk']} · verification {scope['verification']}"]))
    if info["models"]:
        pairs.append(("Next model", [f"{m['role']}: {m['provider']} / {m['model']} · {effort_text(m.get('effort'))}"
                                     for m in info["models"]]))
    if info["now"] is None:
        pairs.append(("Done", f"all {len(info['done'])} steps"))
    else:
        if info["done"]:
            pairs.append(("Done", ", ".join(info["done"])))
        pairs.append(("Now", info["now"]))
        if info["left"]:
            pairs.append(("Left", ", ".join(info["left"])))
    usage = info["model_calls"]
    if usage["total"] or usage["reused_results"] or usage["reused_checks"]:
        split = ", ".join(f"{stage} {count}" for stage, count in sorted(usage["by_stage"].items()))
        text = f"{usage['total']} call{'s' * (usage['total'] != 1)} so far" + (f" ({split})" if split else "")
        if usage.get("this_run"):
            earlier = usage["total"] - usage["this_run"]
            text += f" · {usage['this_run']} in this run" + (f", {earlier} earlier" if earlier > 0 else "")
        if (usage.get("approved") or {}).get("extra"):
            approved = usage["approved"]
            text += (f" · {approved['extra']} beyond the {sum(approved['planned'].values()) - approved['extra']} "
                     "approved with the scope")
            by = usage.get("allowed_by")
            if isinstance(by, dict):
                owner, automatic = by.get("owner", 0), by.get("automatic", 0)
                if owner + automatic == approved["extra"]:
                    if not automatic:
                        text += ", each with your yes"
                    elif not owner:
                        text += ", taken by the automatic run"
                    else:
                        text += f", {owner} with your yes and {automatic} taken by the automatic run"
        if usage["reused_results"]:
            text += f" · {usage['reused_results']} avoided by reusing saved results"
        if usage["reused_checks"]:
            text += f" · {usage['reused_checks']} build check{'s' * (usage['reused_checks'] != 1)} reused"
        pairs.append(("Model use", text))
    if info.get("token_usage"):
        pairs.append(("Tokens", token_usage_lines(info["token_usage"])))
    if info.get("derived_files"):
        found = info["derived_files"]
        pairs.append(("Files", [*(printable(path) for path in found["writer"]),
                              *(line for name, paths in found["derived"].items()
                                for line in (f"Written by {printable(name)} (derived):",
                                             *("  " + printable(path) for path in paths)))]))
    if info.get("recheck"):
        pairs.append(("Recheck", info["recheck"]))
    for name, check in info.get("binary_checks", {}).items():
        proof = check["proof"]
        pairs.append((name, f"{proof['probes']} compiled consumers · recorded proof {proof['digest'][:12]}"))
    if info.get("tests_before_implementation"):
        pairs.append(("Tests first", tests_first_text(info["tests_before_implementation"])))
    if info.get("quota"):
        pairs.append(("Quota", [quota_text(name, item) for name, item in sorted(info["quota"].items())]))
    changes = info.get("baseline_changes")
    if info["approvals"]:
        given = ", ".join(f"{kind} {when(at)}" for kind, at in info["approvals"].items())
        if changes:
            note = "Could not verify these approvals." if changes["action"] == "inspect" else "No longer valid for this baseline."
            pairs.append(("Earlier approvals", f"{given}. {note}"))
        else:
            pairs.append(("Approved", given))
    if info["stopped"]:
        pairs.append(("Stopped", info["stopped"]))
    if changes:
        pairs.append(("Baseline", baseline_text(changes)))
    if info["needs_approval"] and (not changes or changes["action"] == "approve_baseline"):
        pairs.append(("Approve", f"the {info['needs_approval']}"
                      + ("" if info["needs_approval"] == "new baseline" else " are waiting for you"
                         if info["needs_approval"] == "extra model calls" else " is waiting for you")))
    step = info["next"]
    commands = step_commands(step)
    if colour and not step.get("requires_limit"):
        commands = [BOLD_CYAN + ui.single_line(cmd) + RESET for cmd in commands]
    pairs.append(("Next", [step["text"], *commands]))
    if detail:
        pairs.append(("Stage", info["stage"] + (f" (resumes {info['resume_stage']})" if info["resume_stage"] else "")))
        pairs.append(("Source", f"{detail['commit'] or 'pending'} / {detail['source_fingerprint'] or 'pending'}"))
        pairs.append(("Plan", detail["plan_hash"] or "pending"))
        pairs.append(("Spec file", path(detail["specification"])))
        pairs.append(("Evidence", path(detail["evidence_directory"])))
        if detail["untracked_inputs"]:
            pairs.append(("Untracked", list(map(path, detail["untracked_inputs"]))))
        if detail["seconds_by_stage"]:
            pairs.append(("Seconds", ", ".join(f"{k} {v}" for k, v in detail["seconds_by_stage"].items())))
    title = f"{info['id']} · {info['title']}" if info["title"] else info["id"]
    tints = ({"Stopped": BOLD_YELLOW if info["stage"] == "PAUSED" else BOLD_RED, "Next": BOLD_CYAN}
             if colour else None)
    return "\n".join([ui.heading(title) if colour else title, *rows(pairs, 10, tints)])  # one width for every task, so a list of them lines up


def list_text(entries):
    if not entries:
        if ui.terminal():
            return ui.heading("No tasks yet. Add one") + "\n" + ui.command(f'{cli()} new "What you want"')
        return f'No tasks yet. Add one: {cli()} new "What you want"'
    table = [("ID", "STATUS", "PRI", "KIND", "TITLE")]
    table += [(e["id"], e["status"], e["priority"] or "-", e["kind"] or "-", e["title"]) for e in entries]
    widths = [max(len(row[i]) for row in table) for i in range(4)]
    lines = []
    for index, row in enumerate(table):
        cells = [cell.ljust(widths[i]) for i, cell in enumerate(row[:4])]
        if index:
            cells[1] = ui.stage(cells[1], entries[index - 1].get("stage") or "")
        line = "  ".join([*cells, row[4]]).rstrip()
        lines.append(line if index else ui.heading(line))
    return "\n".join(lines)
