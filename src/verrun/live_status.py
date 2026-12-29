"""Read-only task summaries at terminal stage boundaries. No Git or provider queries."""
import textwrap
import unicodedata

from . import metrics, progress, status_views, ui
from .core import VerrunError
from .providers import redact
from .timing import read_timing


def title(flow, width):
    from . import views

    text = views.task_title(flow.root, flow.task, flow.data)
    text = " ".join(redact(progress.printable(text)).split())
    label = f"[{flow.task['id']}] {text}".rstrip()
    # Leave room for an ellipsis. Do not let a title reverse the direction of the status labels.
    label = "".join(c for c in label if unicodedata.category(c) != "Cf")
    used = 0
    for i, char in enumerate(label):
        used += 2 if unicodedata.east_asian_width(char) in {"W", "F"} else 1
        if used > width - 1:
            return label[:i].rstrip() + "…"
    return label


def route(flow):
    """Position on the current path, never elapsed percentage or a claim that earlier steps passed."""
    data = flow.data
    stage = data["stage"]
    if stage in {"BACKLOG", "REFINING"}:
        return "Refine", "Scope depends on refinement"
    if stage == "REFINED" and ("baseline" in data["approvals"]
                               or data["refinement"].get("outcome") != "ready"):
        return None
    from . import views
    steps = views.steps_for(flow.planned(), flow.task)
    current = next((label for label, stages in views.STEPS if stage in stages), None)
    if current not in steps:
        return None
    index = steps.index(current)
    label = "Plan revision" if stage == "CHANGES_REQUIRED" else current
    if current == "Tests" and flow.preserve_route():
        label = "Characterisation tests"
    return f"{index + 1}/{len(steps)} · {label}", " → ".join(steps[index + 1:]) or "Delivery"


def provider_token_summary(runs):
    """Summarize per-provider tokens, cache accounting semantics, and missing measurements."""
    return status_views.provider_token_summary(runs, metrics.tokens(runs or ()))


def usage(flow):
    count = flow.calls_made()
    limit = f"/{flow.call_limit}" if flow.call_limit is not None else ""
    parts = [f"Task calls {count}{limit} started"]
    seconds = read_timing(flow.data, None)["active_seconds"]
    if seconds is not None:
        parts.append(f"{int(seconds)}s active")
    for key, label in (("plan_revisions", "plan revisions"), ("corrections", "corrections"),
                       ("red_corrections", "RED retries")):
        if flow.data.get(key):
            parts.append(f"{label} {flow.data[key]}")
    if count:
        runs = metrics.chronological_runs(flow.state.directory)
        totals = provider_token_summary(runs)
        for provider, values in totals.items():
            if not values["calls_with_usage"]:
                continue
            fields = [f"{values[k]:,} {k}" for k in ("input", "output") if values[k] is not None]
            if fields:
                parts.append(f"{provider} reported tokens " + " / ".join(fields))
        if sum(t["calls_with_usage"] for t in totals.values()) < count:
            parts.append("some usage unreported")
    return " · ".join(parts)


def reporter(flow, *, quiet=False):
    """One small block per change. The existing live line handles work inside a stage."""
    previous = None

    def show():
        nonlocal previous
        if quiet or not ui.terminal() or ui.in_ci():
            return
        try:
            position = route(flow)
            if not position:
                return
            now, left = position
            width = max(24, ui.width(103) - 7)
            lines = [title(flow, width), f"Now    {now}"]
            for prefix, text in (("Next   ", left), ("Usage  ", usage(flow))):
                wrapped = textwrap.fill(text, width, initial_indent=prefix, subsequent_indent=" " * 7)
                lines.append(wrapped)
            block = "\n".join(lines)
        except (VerrunError, OSError, KeyError, TypeError, ValueError, AttributeError, OverflowError):
            # A missing title or a partial local record must never change the task's outcome.
            return
        if block != previous:
            progress.say_panel("\n" + block, panel="Task progress", enclosed=True)
            previous = block

    return show
