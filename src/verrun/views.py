"""Human-readable views of a task: status, next step, approval summaries, change overviews, the report.

Read-only. Every view is built from the task state the controller itself uses, and an approval summary
is built from the exact binding that is stored when the owner approves. The text and the --json form
come from the same dictionary. Outside the policy hash: wording never touches an approval.
"""
from datetime import datetime, timezone
import difflib
import json
import re
import shlex

import subprocess
import time

from . import budget_hint, chosen, commit, delivery
from .cli import cli
from .core import Blocked, VerrunError, INTERRUPTED, State, engine_argv, identity, read_manifest, safe_path, sha, writer_edits
from .display import effort_text
from .intake import with_test_updates
from .progress import BOLD, BOLD_CYAN, BOLD_RED, BOLD_YELLOW, RESET, cut_command, printable
from . import scope_mentions, ui
from .providers import effort_of, redact
from .quality import red_command, required
from .rules import any_cut, blocking_findings, candidate_digest, findings_record, shown_finding
from .metrics import benchmark, benchmark_lines, checkout_quota, exhausted, latest_quota, stop_reason
from .timing import read_timing
from .workflow import (REFUSED_BATCH, TESTS_FIRST, implementation_findings, requires_cross_provider,
                       test_writer_first)


# The owner's view of the pipeline: one step per thing that happens, in order.
STEPS = (
    ("Refine", {"BACKLOG", "REFINING"}),
    ("Scope approval", {"REFINED"}),
    ("Plan", {"PLANNING"}),
    ("Plan review", {"PLAN_READY", "PLAN_REVIEW", "CHANGES_REQUIRED"}),
    ("Plan approval", {"PLAN_APPROVAL_REQUIRED"}),
    ("Tests", {"TEST_IMPLEMENTATION"}),
    ("RED check", {"RED_VERIFICATION"}),
    ("Implementation", {"IMPLEMENTATION"}),
    ("GREEN check", {"GREEN_VERIFICATION"}),
    ("Final review", {"FINAL_REVIEW"}),
    ("Final approval", {"FINAL_APPROVAL_REQUIRED"}),
)
WORKING = {
    "REFINING": "Refining the request against the repository",
    "PLANNING": "Drafting the plan",
    "PLAN_READY": "Plan drafted, independent review is next",
    "PLAN_REVIEW": "Independent plan review",
    "CHANGES_REQUIRED": "Reviewers asked for changes to the plan",
    "PLAN_APPROVAL_REQUIRED": "Plan reviewed, waiting for your approval",
    "TEST_IMPLEMENTATION": "Writing the regression tests",
    "RED_VERIFICATION": "Checking that the new tests fail before the fix",
    "IMPLEMENTATION": "Writing the change",
    "GREEN_VERIFICATION": "Running the full build checks",
    "FINAL_REVIEW": "Independent review of the verified candidate",
    "FINAL_APPROVAL_REQUIRED": "Candidate verified and reviewed, waiting for your approval",
    "COMPLETED": "Completed, the candidate diff is ready for you to apply",
}
INTERRUPTION = {"BLOCKED": "Blocked", "FAILED": "Failed", "PAUSED": "Paused", "CANCELLED": "Cancelled"}
DELIVERED = "Delivered by hand"
APPROVAL_NAMES = {"baseline": "scope", "plan": "plan", "final": "final"}
ACTOR_AUTOMATIC = "automatic · "


def approval_actor(actor):
    """The actor of an approval for the report text: the typed command of an automatic run is shortened."""
    if isinstance(actor, str) and actor.startswith(ACTOR_AUTOMATIC):
        return ACTOR_AUTOMATIC + cut_command(actor.removeprefix(ACTOR_AUTOMATIC))
    return actor


DRIFT = "The source, the specification or the Verrun rules changed after your approval"


def effective_stage(data):
    """The stage the task is at, looking through an interruption to the checkpoint it will resume."""
    if data["stage"] in INTERRUPTED:
        return data.get("resume_stage", "BACKLOG")
    return data["stage"]


def task_title(root, task, data=None):
    """The task's name where it is shown. Once refined it is the refinement's title, the one the commit gets;
    until then it is what the owner typed, which can be a whole description cut at its length limit."""
    refined = ((data or {}).get("refinement") or {}).get("title")
    if refined:
        return refined
    if (data or {}).get("kept_title"):
        return data["kept_title"]  # the name a task had before it was sent back to be refined again
    if task.get("title"):
        return task["title"]
    spec = root / task["directory"] / task.get("spec", "SPEC.md")
    if spec.is_file():
        for line in spec.read_text(errors="replace").splitlines():
            if line.startswith("# "):
                return line[2:].strip().removeprefix(task["id"]).lstrip(" ·:-")
    return ""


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


PLAN_STEPS = {"Plan", "Plan review", "Plan approval"}


def has_plan(cfg, data):
    """Whether the task's pipeline has a plan stage, from saved state alone."""
    pipeline = cfg["pipelines"].get(data.get("pipeline") or cfg["default_pipeline"], {})
    return pipeline.get("plan", True)


def committed_headline(data, root, task_id):
    """The completed wording for a candidate that is already a commit, or None. Git is only read."""
    try:
        made = commit.recorded(root, candidate_digest(data))
    except (VerrunError, KeyError, OSError, subprocess.SubprocessError):
        return None  # status never fails on Git: the wording then stays as it was
    if not made:
        return None
    names = made[1]
    task_branch = commit.branch(task_id)
    name = task_branch if task_branch in names else (sorted(names)[0] if names else "")
    return f"Completed, committed on {name}" if name else "Completed, committed"


def headline(data, attention=None, planned=True, root=None, task_id=None):
    """One sentence saying where the task is."""
    if data["stage"] == "CANCELLED":
        hand = data.get("delivered_by_hand")
        if isinstance(hand, dict):
            return DELIVERED + (f", commit {hand['commit']}" if hand.get("commit") else "")
        return f"{INTERRUPTION['CANCELLED']} at: {current_step(data, planned) or 'the start'}"
    if data.get("stale") or attention:
        return "Needs a new baseline approval" if is_drift(data, attention) else "Needs attention"
    stage = data["stage"]
    if stage in INTERRUPTED:
        return f"{INTERRUPTION[stage]} at: {current_step(data, planned) or 'the start'}"
    if stage == "BACKLOG":
        return "Registered, not refined yet"
    if stage == "REFINED":
        outcome = data.get("refinement", {}).get("outcome", "ready")
        if outcome != "ready":
            return f"Refinement ended as {outcome.replace('_', ' ')}, needs your decision"
        if "baseline" not in data["approvals"]:
            return "Specification refined, waiting for your approval"
        return "Specification approved, ready to " + ("plan" if planned else "write the tests and the change")
    if stage == "COMPLETED" and root is not None and task_id:
        return committed_headline(data, root, task_id) or WORKING[stage]
    return WORKING[stage]


def is_drift(data, attention):
    return bool(data.get("stale") or (attention and ("drifted" in attention or "--baseline" in attention)))


def steps_for(planned=True, scope=None):
    """The same route for live, status and report. Before refinement the test scope is unknown."""
    steps = [name for name, _ in STEPS if planned or name not in PLAN_STEPS]
    if scope and "test_files" in scope:
        if not scope["test_files"]:
            steps.remove("Tests")
        if not scope["test_files"] or scope.get("verification", "red") != "red":
            steps.remove("RED check")
    return steps


def current_step(data, planned=True):
    stage = effective_stage(data)
    if stage == "COMPLETED":
        return None
    name = next(name for name, stages in STEPS if stage in stages)
    if stage == "REFINED":
        if data.get("refinement", {}).get("outcome", "ready") != "ready":
            name = "Refine"
        elif "baseline" in data["approvals"]:
            name = "Plan" if planned else "Tests"
    if name == "Tests" and data.get("refinement", {}).get("test_files") == []:
        name = "Implementation"
    return name


def progress(data, planned=True):
    steps = steps_for(planned, data.get("refinement"))
    current = current_step(data, planned)
    if current is None:
        return steps, None, []
    index = steps.index(current)
    return steps[:index], current, steps[index + 1:]


def roles_for(flow, stage):
    """The roles that make the next model call, empty when the next step is a build check or the owner's."""
    if stage in {"BACKLOG", "REFINING"}:
        return ["refiner"]
    if stage in {"REFINED", "PLANNING"}:
        return ["planner"] if flow.planned() else ["test_writer"]
    if stage in {"PLAN_READY", "PLAN_REVIEW"}:
        return flow.review_roles()
    if stage == "CHANGES_REQUIRED":
        return ["orchestrator"]
    if stage == "TEST_IMPLEMENTATION":
        # A mixed final review: the implementation writer follows the test writer.
        return ["test_writer", "developer"] if flow.data.get("pending_implementation") else ["test_writer"]
    if stage == "IMPLEMENTATION":
        return ["developer"]
    if stage == "FINAL_REVIEW":
        return ["code_reviewer"]
    return []


def models(flow, roles):
    found = []
    for role in roles:
        try:
            model = flow.model_for(role)
        except (Blocked, KeyError):
            continue
        found.append({"role": role, "provider": model["provider"], "model": model["model"],
                      "effort": effort_of(model)})
    return found


def calls_text(calls):
    """One line per model call, in columns: the stage, who runs it on which model, and what it is for."""
    table = [(call["stage"], call["role"], f"{call['provider']}/{call['model']} · {effort_text(call.get('effort'))}",
              call["purpose"]) for call in calls]
    widths = [max(len(row[column]) for row in table) for column in range(3)] if table else []
    return ["  ".join([*(row[column].ljust(widths[column]) for column in range(3)), row[3]]) for row in table]


def live_flags(flow, provider=None):
    """The one-command flags a live command would need here: the consents ./verrun setup has not saved.

    With `provider`, the command itself names the provider for the remaining stages (--provider), which
    for Claude is also its authorization. A provider remembered for the task is not: it never takes the
    place of a consent that was not given or was taken back.
    """
    confirmed = flow.cfg["verrun"].get("subscription_confirmed", False)
    if provider:
        return ["--subscription-only"] if provider != "local" and not confirmed else []
    stage = effective_stage(flow.data)
    roles = ["developer", "test_writer", "code_reviewer"]
    if flow.planned():
        roles += ["planner", "orchestrator", "architect", "tester"]
    if flow.security_review():
        roles.append("security_reviewer")
    if stage in {"BACKLOG", "REFINING"}:
        roles = ["refiner"]
    active = models(flow, roles)
    local_only = len(active) == len(roles) and all(item["provider"] == "local" for item in active)
    flags = ["--subscription-only"] if not confirmed and not local_only else []
    if (not flow.cfg["verrun"].get("claude_authorized", False)
            and any(item["provider"] == "claude" for item in active)):
        flags.append("--authorize-claude")
    return flags


LIVE = {"refine", "plan", "review-plan", "run", "resume"}


AUTOMATIC = {"run", "resume"}  # the task commands that take --auto and --max-calls


def command(flow, verb, *extra, live=False):
    """A command for this task. live: it calls a model, so in an automatic run, run and resume go on automatically.

    Consents are never added as flags: ./verrun setup saves them once (next_step puts it first when needed).
    Other commands, refine included, have no --auto: a person decides on them.
    """
    more = getattr(flow, "auto_flags", None) if live and verb in AUTOMATIC else None
    return " ".join([cli(), verb, flow.task["id"], *extra, *(more() if more else [])])


def worktree_lines(flow, path, head=None):
    """Local diagnostic commands. The engine still verifies an imported commit on fresh copies."""
    options, data = flow.cfg["quality"], flow.data
    lines = ["Local checks run project code in this folder.", ui.next_command(f"cd {shlex.quote(str(path))}")]
    if flow.red_route() and flow.task.get("red_suite") and options.get("red"):
        argv, _ = red_command(flow.task, options["red"])
        lines += ["RED · run with test changes only, before the fix", ui.next_command(shlex.join(engine_argv(argv)))]
    else:
        lines.append("RED · no RED check for this scope")
    lines.append("GREEN · run with the full change")
    for check in [*options.get("derived", []), *options["checks"]]:
        if required(check, flow.task):
            lines += [f"  # {printable(check['name'])}", ui.next_command(shlex.join(engine_argv(check["argv"])))]
    reviews = []
    pending = data.get("blocking_review") or {}
    if pending.get("candidate") == flow.candidate_hash():
        reviews.append(pending["review"])
    for key in ("security_final_review", "final_review"):
        review = data.get(key) or {}
        if review.get("binding", {}).get("diff_hash") == flow.candidate_hash():
            reviews.append(review)
    if effective_stage(data) in {"PLAN_REVIEW", "CHANGES_REQUIRED"}:
        reviews.extend(data["reviews"].get(data.get("review_round"), {}).values())
    findings = dict.fromkeys(printable(redact(shown_finding(f))) for r in reviews for f in blocking_findings(r))
    if findings:
        lines.extend(["Open blocking findings", *(f"  - {item}" for item in findings)])
    if data.get("approvals", {}).get("baseline") and not data.get("engine_commit"):
        lines += [f"To propose a local commit with parent {data['baseline']['commit']}, run in the original checkout",
                  ui.next_command(command(flow, "resume", "--from-commit", head or "SHA"))]
    return lines


KEEP = object()  # baseline_outlook: the saved refinement can be kept
REFINE = object()  # baseline_outlook: a file of the scope or the specification changed


def delivered(data):
    """The record of a task the owner delivered by hand, or None. The same test as the headline and the next step."""
    hand = data.get("delivered_by_hand")
    return hand if data.get("stage") == "CANCELLED" and isinstance(hand, dict) else None


def delivered_text(task_id, hand):
    """What a command that would change a task delivered by hand answers instead. Built from the saved record only."""
    made = f" (commit {hand['commit']})" if hand.get("commit") else ""
    return (f"[VERRUN] {task_id} was delivered by hand on {(hand.get('at') or '')[:10]}{made}. "
            f"It is final: nothing was reopened or changed.\n\nNext:\n  {cli()} report {task_id}")


def _baseline_assessment(flow):
    """Explain the same two decisions Rules.approve makes, using one source snapshot."""
    data = flow.data
    if "baseline" not in data:
        # A stale marker alone still calls for establishing a baseline. There is nothing to compare yet.
        return None, KEEP
    try:
        baseline = data["baseline"]
        replacement = identity(flow.root, flow.cfg)
        task_hash = sha(flow.spec_path.read_bytes())
        affected = None
        if detail := data.get("refinement"):
            paths = set(detail["paths"] + detail["test_files"] + detail["implementation_files"])
            affected = sum(baseline["manifest"].get(path) != replacement["manifest"].get(path)
                           for path in paths)
        current = flow.refinement_current(replacement, task_hash)
        outlook = (flow.scope_problem() or KEEP) if current else REFINE
        changes = {"source_changed": baseline != replacement,
                   "specification_changed": task_hash != data["task_hash"],
                   "policy_changed": flow.policy_hash() != data["policy_hash"],
                   "affected_files": affected,
                   "scope_rejected": current and outlook is not KEEP,
                   "action": "approve_baseline" if outlook is KEEP else "refine"}
        return changes, outlook
    except (VerrunError, OSError, KeyError, AttributeError, TypeError, subprocess.SubprocessError):
        return {"action": "inspect"}, None


def baseline_outlook(flow):
    """Legacy outlook. Advice uses baseline_changes to distinguish an unreadable comparison."""
    return _baseline_assessment(flow)[1] or KEEP


def baseline_changes(flow):
    """A path-free summary for both the terminal and structured status."""
    return _baseline_assessment(flow)[0]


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


def stopped_reason(data, attention=None):
    if attention:
        return DRIFT if is_drift(data, attention) else attention
    if data.get("stale"):
        return DRIFT
    if data["stage"] in INTERRUPTED and data["events"]:
        note = next((e["note"] for e in reversed(data["events"])
                     if e["to"] == data["stage"] and e["from"] != e["to"]), data["events"][-1]["note"])
        return note
    return None


def next_step(flow, attention=None, *, changes=None):
    """What the owner does next: one sentence and the exact commands, most useful first.

    A command that calls a model comes after ./verrun setup while this project lacks a consent it needs.
    """
    step = following(flow, attention, changes=changes)
    if live_flags(flow) and any(item.split()[1] in LIVE for item in step["commands"]):
        step = {"text": step["text"] + f" First give this project your consent: {cli()} setup.",
                "commands": [f"{cli()} setup", *step["commands"]]}
    return step


REPLAYS = "A resume replays this saved answer: add --retry-agent to ask again"  # the engine's own stop wording
WRONG_LINES = "The implementation writer says that a change of existing test lines approved with the scope is wrong ("
WRONG_LINES_END = " to ask the writer again."
ASKS_ANEW = " Another correction from here would only repeat it. To ask the writer anew: "
ASKS_ANEW_END = ". To change what is asked for, edit "


def asks_again(note, task_id, before, after):
    """Whether a command saved in a stop note is `<one launcher> resume <this task> --retry-agent`, nothing more.

    The launcher is whatever Verrun was started by when the note was written (./verrun, verrun, a quoted engine
    path), so it need not be today's. It is only checked to be one shell word; it is never run or shown.
    """
    _, opening, remainder = note.rpartition(before)
    fragment, closing, _ = remainder.partition(after)
    if not opening or not closing:
        return False
    launcher, tail, rest = fragment.rpartition(f" resume {task_id} --retry-agent")
    if not tail or rest or not launcher.isprintable() or launcher != launcher.strip():
        return False
    try:
        words = shlex.split(launcher)
    except ValueError:  # an unfinished quote
        return False
    return len(words) == 1 and bool(words[0]) and not words[0].startswith("-")


def writer_retry_step(flow):
    """Only offer a fresh answer when the engine's own stop says a plain resume would repeat the saved one.

    The stop is recognised by its exact wording and stage; the command is built here, never taken from the note.
    Only the launcher in a saved command may differ from today's. It is advice only: nothing runs and no approval
    is given.
    """
    data, stage = flow.data, flow.data.get("resume_stage")
    if data["stage"] != "BLOCKED" or stage not in {"REFINING", "IMPLEMENTATION", "TEST_IMPLEMENTATION"}:
        return None
    reason = stopped_reason(data) or ""
    name = flow.task["id"]
    if stage == "REFINING":
        if not reason.endswith(". " + REPLAYS):
            return None
        text = ("The saved refinement proposed a change of existing test lines that was refused. Request a fresh "
                "refinement with a new model call.")
    elif stop_reason({"note": reason}) == "writer_no_changes" and REPLAYS in reason:
        if stage == "IMPLEMENTATION" and ", or --recheck to build the same candidate" in reason:
            try:
                if flow.recheck_refusal() is None:
                    return {"text": "Choose one. Recheck the same candidate or request a fresh writer answer.",
                            "commands": [command(flow, "resume", "--recheck", live=True),
                                         command(flow, "resume", "--retry-agent", live=True)]}
            except (Blocked, KeyError, OSError):
                pass  # Without a matching candidate, only offer a fresh answer.
        text = "Read the writer's report, then request a fresh answer with a new model call."
    elif (stage == "IMPLEMENTATION" and reason.startswith(WRONG_LINES) and reason.endswith(WRONG_LINES_END)
          and asks_again(reason, name, " --baseline, or ", WRONG_LINES_END)):
        text = ("Read the writer's report. Only you can correct the specification and approve the baseline again. "
                "If the approved lines are right, request a fresh writer answer with a new model call.")
    elif reason.startswith("No progress: ") and asks_again(reason, name, ASKS_ANEW, ASKS_ANEW_END):
        text = ("The writer sent a refused proposal again. Read the reason, then request a fresh answer with a new "
                "model call.")
    else:
        return None
    return {"text": text, "commands": [command(flow, "resume", "--retry-agent", live=True)]}


def quota_returned(quota, failed_at, now):
    """A refusal without a known reset needs newer positive evidence before suggesting another call."""
    observed = quota.get("observed_at") or ""
    if quota.get("status") == "allowed":
        return observed > failed_at
    reset = quota.get("resets_at")
    return quota.get("status") == "rejected" and bool(reset) and reset <= now and observed >= failed_at


def independent_quota_advice(flow, latest, spent, now):
    """Keep the configured roles. A refusal before the call names the provider in the stop event."""
    label = stopped_reason(flow.data).removesuffix(": quota")
    before_call = label in flow.cfg["providers"]
    name = label if before_call else spent.get("provider")
    quota = latest.get(name, {})
    failed_at = "" if before_call else spent.get("finished_at") or ""
    reason = "This pipeline requires cross-provider review. Keep the configured providers."
    if reset := exhausted(quota, now):
        advice = f"Wait until {epoch(reset)}, then check status again."
    elif quota_returned(quota, failed_at, now):
        return {"text": f"{reason} The reported limit has lifted. Resume with the current roles.",
                "commands": [command(flow, "resume", live=True)]}
    else:
        advice = "Wait for quota to return. Check the provider before resuming with the current roles."
    return {"text": f"{reason} {advice}", "commands": [command(flow, "status")]}


def quota_advice(flow):
    """An earlier refusal may be from a different task, even before this task made a call."""
    runs = flow.data.get("runs", [])
    spent = max((run for run in runs if run.get("failure_kind") == "quota"),
                key=lambda run: run.get("finished_at", ""), default={})
    latest = checkout_quota(flow.state.directory.parent)
    now = int(time.time())
    if requires_cross_provider(flow.cfg, flow.pipeline):
        return independent_quota_advice(flow, latest, spent, now)
    available, resets = [], []
    for name in sorted(flow.cfg["providers"]):
        quota = latest.get(name, {})
        if lifts := exhausted(quota, now):
            resets.append(lifts)
            continue
        if name == spent.get("provider") and not quota_returned(quota, spent.get("finished_at") or "", now):
            continue
        available.append(name)
    if available:
        return {"text": "The provider ran out of quota. Continue on a signed-in provider with available quota.",
                "commands": [command(flow, "resume", "--provider", name, live=True) for name in available]}
    until = f" until {epoch(min(resets))}" if resets else " for quota to return"
    return {"text": f"No alternative provider is available. Wait{until}, then check status again.",
            "commands": [command(flow, "status")]}


def following(flow, attention, *, changes=None):
    data = flow.data
    stage = data["stage"]
    if stage == "CANCELLED" and isinstance(data.get("delivered_by_hand"), dict):
        return {"text": "Finished by hand. Nothing more to run.", "commands": [command(flow, "report")]}
    if is_drift(data, attention):
        changes = changes or baseline_changes(flow) or {}
        if changes.get("action") == "inspect":
            return {"text": "Resolve the baseline comparison problem and check status again.",
                    "commands": [command(flow, "status")]}
        if changes.get("action") == "refine":
            if changes["affected_files"] is None:
                return {"text": "No refinement is saved. Refine the task against the current source (one model call).",
                        "commands": [command(flow, "refine", live=True)]}
            return {"text": "The files of this task, its specification or the rules changed, so the scope must be "
                            "refined again (one model call). Approving a new baseline with "
                            f"{command(flow, 'approve', '--baseline')} would only send the task back to refine.",
                    "commands": [command(flow, "refine", live=True)]}
        return {"text": "See what changed and approve the new baseline. No model is called.",
                "commands": [command(flow, "approve", "--baseline")]}
    if data.get("pending_scope"):
        return {"text": "Review the additional scope, then resume the saved work.",
                "commands": [command(flow, "approve"), command(flow, "resume", live=True)]}
    if attention:
        return {"text": "Resolve this, then look at the task again.", "commands": [command(flow, "status")]}
    if stage in INTERRUPTED:
        # Older saved runs may be in directory order. The blocking event identifies the stop.
        if stage == "BLOCKED" and (stopped_reason(data) or "").endswith(": quota"):
            return quota_advice(flow)
        if stage == "BLOCKED" and data.get("resume_stage") == "BACKLOG":
            # Stopped before the request was refined, so there is no checkpoint for resume to continue from.
            return {"text": "Fix what stopped it, then refine the request against the repository (one model call).",
                    "commands": [command(flow, "refine", live=True)]}
        if stage == "PAUSED":
            if step := budget_action(flow, stopped_reason(data), flow.calls_made()):
                return step
        if limit_stop(data):
            return limit_next(flow)
        if step := writer_retry_step(flow):
            return step
        text = ("Continue from the saved checkpoint." if stage in {"PAUSED", "CANCELLED"}
                else "Fix what stopped it, then continue from the saved checkpoint.")
        return {"text": text, "commands": [command(flow, "resume", live=True)]}
    if stage == "BACKLOG":
        return {"text": "Refine the request against the repository (one model call).",
                "commands": [command(flow, "refine", live=True)]}
    if stage == "REFINED":
        if data.get("refinement", {}).get("outcome", "ready") != "ready":
            return {"text": "Read the outcome and its open questions, then decide whether to refine again.",
                    "commands": [command(flow, "show"), command(flow, "refine", live=True)]}
        if "baseline" not in data["approvals"]:
            return {"text": "Read the specification, then approve its scope.",
                    "commands": [command(flow, "show"), command(flow, "approve")]}
        return {"text": ("Plan the change and have the plan reviewed." if flow.planned() else
                         "Write the tests and the change, verify them and have the result reviewed."),
                "commands": [command(flow, "run", live=True)]}
    if stage == "PLAN_APPROVAL_REQUIRED":
        return {"text": "Read the reviewed plan, then approve it.",
                "commands": [command(flow, "show", "--plan"), command(flow, "approve")]}
    if stage == "FINAL_APPROVAL_REQUIRED":
        return {"text": "Look at the verified candidate, then approve it.",
                "commands": [command(flow, "diff"), command(flow, "approve")]}
    if stage == "COMPLETED":
        info = delivery_lookup(flow)
        if info is None:
            path = (flow.state.directory / "candidate.diff").relative_to(flow.root).as_posix()
            return {"text": "Commit the candidate on a branch of its own, or apply it yourself. Nothing is merged "
                            "or pushed for you.",
                    "commands": [command(flow, "diff"), command(flow, "commit"), f"git apply --check {path}"]}
        if info["state"] == "unverified":
            return {"text": "The archived patch could not be verified under the current policy.",
                    "commands": [command(flow, "report")]}
        if info["state"] == "committed":
            return {"text": f"Committed as {info['sha'][:10]}"
                            + (f", in {', '.join(info['branches'])}" if info["branches"] else "")
                            + ". Nothing is merged or pushed for you.", "commands": [command(flow, "diff")]}
        if info["state"] == "patch":
            text, cmds = commit.patch_next_step(info)
            return {"text": text, "commands": cmds}
        path = (flow.state.directory / "candidate.diff").relative_to(flow.root).as_posix()
        return {"text": "Not committed yet. Commit the candidate on a branch of its own, or apply it yourself. "
                        "Nothing is merged or pushed for you.",
                "commands": [command(flow, "diff"), command(flow, "commit"), f"git apply --check {path}"]}
    return {"text": "Continue the pipeline from here.", "commands": [command(flow, "resume", live=True)]}


def pending_approval(data, attention=None):
    if is_drift(data, attention):
        return "new baseline"
    stage = data["stage"]
    if stage == "PLAN_APPROVAL_REQUIRED":
        return "plan"
    if stage == "FINAL_APPROVAL_REQUIRED":
        return "final"
    if ("baseline" not in data["approvals"] and stage == "REFINED"
            and data.get("refinement", {}).get("outcome", "ready") == "ready"):
        return "scope"
    return None


def tests_first_status(data):
    """The run of the new tests before implementation as data, or None for a task that has none."""
    gate = next((item for item in reversed(data.get("gates", [])) if item.get("gate") == TESTS_FIRST), None)
    if gate is None:
        return None
    return {"outcome": gate.get("outcome") or ("passed" if gate.get("passed") else "failed"),
            **{key: gate.get(key) for key in ("tests", "failures", "errors", "reason", "evidence", "command", "suite")},
            "not_passed": list(gate.get("not_passed") or []), "no_report": bool(gate.get("no_report")),
            "stale": bool(data.get("tests_first_stale"))}


def tests_first_text(shown):
    """The result of the new tests before implementation in one line for status and report."""
    def plain(text):
        return "".join(c if c.isprintable() else "?" for c in str(text))

    outcome = shown.get("outcome")
    if outcome == "passed":
        text = f"passed ({shown.get('tests')} tests)"
    elif outcome == "failed":
        names = [plain(name) for name in shown.get("not_passed") or []]
        if names:
            text = "failed: " + ", ".join(names[:10]) + (f" and {len(names) - 10} more" if len(names) > 10 else "")
        else:
            text = "failed: no test report" if shown.get("no_report") else "failed: see evidence"
    else:
        text = "not run: " + plain(shown.get("reason") or "no reason recorded")
    return text + (" (before the test correction)" if shown.get("stale") else "")


def commit_lookup(flow):
    """Git's answer for the candidate as (commit, known). status never fails on Git: when Git cannot be read,
    the commit is None and known is False, so it is not known that nothing is committed."""
    try:
        return commit.recorded(flow.root, flow.candidate_hash()), True
    except (VerrunError, KeyError, OSError, subprocess.SubprocessError):
        return None, False


def delivery_lookup(flow):
    """Unified delivery state lookup for status views; returns None when Git cannot be read."""
    try:
        info = commit.delivery_state(flow)
        if info["state"] == "committable" and flow.data.get("patch_delivery"):
            # A branch conflict may have cleared since the owner chose a patch.
            path = (flow.state.directory / "candidate.diff").relative_to(flow.root).as_posix()
            info = {"state": "patch", "reason": None, "patch": commit.patch_status(flow.root, flow.data),
                    "diff_path": path}
        if info["state"] == "patch" and not delivery.verified_patch(flow):
            return {"state": "unverified"}
        return info
    except (VerrunError, KeyError, OSError, subprocess.SubprocessError):
        return None


def stop_code(data, attention, approval, following):
    """Stable reason for clients. Keep the explanatory text and alternatives separately."""
    if is_drift(data, attention):
        return "baseline_changed"
    if data.get("pending_scope"):
        return "scope_extension"
    if attention:
        return "attention"
    if limit_stop(data):
        return "correction_limit" if not stopped_reason(data).startswith("Plan") else "plan_limit"
    if following.get("requires_limit"):
        return "call_limit"
    if approval:
        return "approval"
    if data["stage"] in INTERRUPTED:
        return data["stage"].lower()
    return None


def status(flow, attention=None, *, settled=False):
    """Everything the status view says, as data. The text view and --json both come from this.
    Only the status command passes settled: a cancelled task then waits for no approval and is not working.
    show, describe and report still show a drifted cancelled task as waiting, by design and out of scope."""
    data = flow.data
    done, current, left = progress(data, flow.planned())
    calls = {}
    for run in data.get("runs", []):
        calls[run["stage"]] = calls.get(run["stage"], 0) + 1
    reused = data.get("reused", [])
    pipeline = flow.cfg["pipelines"][flow.pipeline]
    stage = effective_stage(data)
    cancelled = settled and data["stage"] == "CANCELLED"
    changes = baseline_changes(flow) if is_drift(data, attention) and not delivered(data) else None
    # A live, open task cannot ask for approval while it still needs a fresh refinement or inspection.
    action = changes["action"] if changes and settled and data["stage"] not in {"CANCELLED", "COMPLETED"} else None
    blocked_approval = action in {"refine", "inspect"}
    approval = None if cancelled or blocked_approval else pending_approval(data, attention)
    timing = read_timing(data, approval)
    following = ({"text": "Verrun is working. Refresh this view to follow the running task.",
                  "commands": [command(flow, "status")]}
                 if timing["activity"] == "working" and not attention else next_step(flow, attention, changes=changes))
    if cancelled and timing["activity"] == "working":
        timing = {**timing, "activity": "cancelled"}
    waiting = approval or timing["approval"]
    label = {"refine": "Needs a new refinement", "inspect": "Needs a baseline check"}.get(action)
    return {
        "status_version": 1,
        **({"baseline_changes": changes} if changes else {}),
        "stop_code": stop_code(data, attention, waiting, following),
        "id": flow.task["id"],
        "title": printable(task_title(flow.root, flow.task, data)),
        "kind": flow.task.get("kind"),
        "priority": flow.task.get("priority"),
        "stage": data["stage"],
        "resume_stage": data.get("resume_stage") if data["stage"] in INTERRUPTED else None,
        "status": label or headline(data, attention, flow.planned(), flow.root, flow.task["id"]),
        "delivered_by_hand": (data["delivered_by_hand"] if data["stage"] == "CANCELLED"
                              and isinstance(data.get("delivered_by_hand"), dict) else None),
        "pipeline": flow.pipeline,
        "review_independence": pipeline.get("independence", "provider"),
        "models": [] if data["stage"] == "COMPLETED" else models(flow, roles_for(flow, stage)),
        "scope": ({key: data["refinement"][key] for key in
                   ("outcome", "risk", "verification", "test_files", "implementation_files")}
                  if "refinement" in data else None),
        "done": done, "now": current, "left": left,
        "timing": timing,
        "model_calls": {"total": len(data.get("runs", [])), "by_stage": calls,
                        "this_run": len(getattr(flow, "session", [])), "approved": data.get("model_calls"),
                        "allowed_by": data.get("extra_calls_by"),
                        "reused_results": sum(not item.startswith("check:") for item in reused),
                        "reused_checks": sum(item.startswith("check:") for item in reused)},
        "quota": latest_quota(data.get("runs", [])),
        "stopped": ("The saved baseline needs a new comparison" if action == "inspect" else
                    "The saved baseline changed" if action and not data.get("approvals") else
                    printable(stopped_reason(data, attention))),
        "approvals": {APPROVAL_NAMES.get(kind, kind): item.get("at") for kind, item in data["approvals"].items()},
        "needs_approval": waiting,
        "next": following,
        "tests_before_implementation": tests_first_status(data),
        **({"derived_files": {"writer": [path for path in sorted(data.get("edits") or {}) if path not in data["derived"]],
                              "derived": derived_groups(data)}} if data.get("derived") else {}),
        **({"recheck": note} if (note := flow.recheck_note()) else {}),
    }


def openness(flow, info):
    """finished, waiting or open for a task, from the info of status(..., settled=True)."""
    if info["stage"] == "CANCELLED":
        return "finished"
    if info["stage"] == "COMPLETED":
        made, known = commit_lookup(flow)
        if made:
            return "finished"
        if known:
            return "waiting"
    return "waiting" if info["needs_approval"] else "open"


def finished_line(count):
    if count == 1:
        return f"1 finished task is not shown. See it with: {cli()} list"
    return f"{count} finished tasks are not shown. See them with: {cli()} list"


def technical(flow):
    """Identities and paths for --verbose and --json: the detail the normal view leaves out."""
    data, baseline = flow.data, flow.data.get("baseline", {})
    durations = {}
    for run in data.get("runs", []):
        durations[run["stage"]] = round(durations.get(run["stage"], 0) + (run.get("seconds") or 0), 1)
    for gate in data.get("gates", []):
        durations[gate["gate"]] = round(durations.get(gate["gate"], 0) + (gate.get("seconds") or 0), 1)
    return {
        "commit": baseline.get("commit"), "source_fingerprint": baseline.get("fingerprint"),
        "untracked_inputs": baseline.get("untracked", []),
        "task_hash": data.get("task_hash"), "policy_hash": data.get("policy_hash"),
        "plan_hash": data.get("plan", {}).get("sha256"),
        "specification": flow.spec_path.relative_to(flow.root).as_posix(),
        "evidence_directory": flow.state.directory.relative_to(flow.root).as_posix(),
        "seconds_by_stage": durations,
    }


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


# The owner may grant one more round only at a verified final-review stop.
LIMIT_STOPS = ("Correction limit reached", "RED assertion was not demonstrated after", "Plan revision limit reached")
BY_OWNER = "Interrupted by owner"  # the note of a Ctrl-C (main.py): the block says it in its own words
NO_NEW_CORRECTION = "Going on from the checkpoint or a higher --max-calls gives no new correction."


def one_line(text):
    """Text from a model or a file on one printable line: no newline, no escape sequence."""
    return " ".join("".join(char if char.isprintable() else " " for char in str(text)).split())


def limit_stop(data):
    """A task blocked at a correction or revision limit."""
    return data.get("stage") == "BLOCKED" and (stopped_reason(data) or "").startswith(LIMIT_STOPS)


def limit_next(flow):
    """Offer a single targeted correction only for a review of this verified candidate."""
    data = flow.data
    if (review := flow.review_at_limit()) and review["candidate"] == data.get("verified_candidate") == flow.candidate_hash():
        return {"text": "Inspect the findings. At a terminal you can approve one extra correction and review.",
                "commands": [command(flow, "diff"), command(flow, "resume"),
                             command(flow, "close", "--delivered-by-hand"), command(flow, "cancel")]}
    if data.get("edits") or data.get("exported_diff"):
        look, what = command(flow, "diff"), "the findings and the candidate"
    elif data.get("plan"):
        look, what = command(flow, "show", "--plan"), "the plan"
    else:
        look, what = command(flow, "show"), "the task"
    return {"text": f"Read {what}, then finish it yourself or give it up. {NO_NEW_CORRECTION}",
            "commands": [look, command(flow, "close", "--delivered-by-hand"), command(flow, "cancel")]}


def mixed_round(flow, review):
    """Whether a final review that asks for changes sends both writers: the same routing as Workflow.correction."""
    blocking = blocking_findings(review)
    flagged, updated = bool(review.get("test_changes")), flow.updated_paths()
    return bool(blocking and flow.test_route() and test_writer_first(flow.task, blocking, flagged, updated)
                and implementation_findings(flow.task, blocking, guess=flagged, updated=updated))


def calls_needed(flow):
    """Calls still needed, including required reviews. Only a matching saved round is exact."""
    return call_estimate(flow)[0]


def call_estimate(flow):
    """Return (calls, is_refused_round) so the display never presents a guess as a reservation."""
    data = flow.data
    try:
        stage = effective_stage(data)
        batch = data.get(REFUSED_BATCH)
        if batch and (calls := budget_hint.refused_calls(batch, stage, flow.candidate_hash())):
            return calls, True
        roles = roles_for(flow, stage)
        if not roles:
            return None, False
        needed, allowance = len(roles), data.get("model_calls")
        if stage in {"PLAN_READY", "PLAN_REVIEW"} and allowance:  # a review that is saved is not a call to come
            # A revised plan is reviewed under "rereview"; an old state with no round counts as the first review.
            key = "rereview" if data.get("review_round") == "rereview" else "review"
            needed = min(needed, allowance["planned"].get(key, 0) - allowance["started"].get(key, 0))
        elif (stage == "FINAL_REVIEW" and (review := data.get("final_review"))
              and review.get("verdict") == "CHANGES_REQUIRED" and mixed_round(flow, review)):
            # A mixed final review that the limit stopped: both writers and the reviews that follow them are to come.
            needed += 2 + (1 if flow.security_review() else 0)
        elif stage == "FINAL_REVIEW" and flow.security_review() and not data.get("security_final_review"):
            needed += 1  # the security review is still to come, and the code review after it
        elif stage == "TEST_IMPLEMENTATION" and data.get("pending_implementation"):
            needed += 2 if flow.security_review() else 1  # the final reviews that follow both writers
        elif stage == "IMPLEMENTATION" and (data.get("corrections", 0) > 0 or flow.review_corrections()):
            needed += 2 if flow.security_review() else 1  # the final reviews that follow a correction
        return (needed if needed > 0 else None), False
    except (Blocked, KeyError, AttributeError, TypeError):
        return None, False


def over_limit(flow, reason, total):
    """Compatibility view for callers that only need the spent and outstanding counts."""
    stop = budget_stop(flow, reason, total)
    return (stop.used, stop.needed) if stop else None


def budget_action(flow, reason, total):
    stop = budget_stop(flow, reason or "", total)
    if stop:
        return {"text": stop.explanation(), "requires_limit": True,
                "commands": [command(flow, "resume", "--auto", "--max-calls", "N")]}


def budget_stop(flow, reason, total):
    limit = (flow.data.get("autonomy") or {}).get("limit")
    batch = flow.data.get(REFUSED_BATCH)
    if limit is None and isinstance(batch, dict):
        limit = batch.get("limit")
    return budget_hint.stop(reason, total, limit, lambda: call_estimate(flow), batch)


def safe_text(flow):
    """What is safe, from the saved state only: a candidate, its last checks and a commit."""
    data = flow.data
    saved = bool(data.get("edits") or data.get("exported_diff"))
    parts = ["The candidate and the evidence are saved." if saved else "No candidate is saved yet."]
    try:
        if saved and data.get("verified_candidate") == flow.candidate_hash():
            parts.append("Its last checks passed.")
    except (Blocked, KeyError, TypeError, AttributeError):
        pass
    made, known = commit_lookup(flow)
    if made:
        parts.append(f"Committed as {made[0][:10]}.")
    elif known:
        parts.append("Nothing was committed.")
    return " ".join(parts)


def stop_block(flow, info, setup=None):
    """The last block of a stop: rows of (label, sentences, commands, tone). None unless the task is blocked,
    failed, paused or waits for the owner. Use the action returned to the other clients."""
    stage, waiting = info["stage"], None if setup else info.get("needs_approval")
    if stage in {"COMPLETED", "CANCELLED"} or not (setup or stage in {"BLOCKED", "FAILED", "PAUSED"} or waiting):
        return None
    reason = setup[0] if setup else info["stopped"]  # setup: (reason, command) of a run that stopped for a consent
    shown = one_line(reason) if reason else f"Waiting for your approval of the {waiting}"
    if shown.startswith(BY_OWNER):
        shown = "You interrupted the run; the checkpoint is saved"
    following = ({"text": "Give this project your consent, then continue.",
                  "commands": [f"{cli()} setup", one_line(setup[1])]} if setup else info["next"])
    if stage == "PAUSED" and not setup and "status_version" not in info:
        following = budget_action(flow, reason, info["model_calls"]["total"]) or following
    text, commands = following["text"], list(following["commands"])
    if following.get("requires_limit"):
        commands[0] = "Type " + commands[0]
    first = ("YOUR DECISION" if waiting else "STOPPED", BOLD_YELLOW if waiting or stage == "PAUSED" else BOLD_RED)
    return [(first[0], [f"{info['id']} · {shown}"], [], first[1]),
            ("SAFE", [safe_text(flow)], [], BOLD),
            ("NEXT", [text], commands, BOLD_CYAN)]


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
    if info.get("derived_files"):
        found = info["derived_files"]
        pairs.append(("Files", [*(printable(path) for path in found["writer"]),
                              *(line for name, paths in found["derived"].items()
                                for line in (f"Written by {printable(name)} (derived):",
                                             *("  " + printable(path) for path in paths)))]))
    if info.get("recheck"):
        pairs.append(("Recheck", info["recheck"]))
    if info.get("tests_before_implementation"):
        pairs.append(("Tests first", tests_first_text(info["tests_before_implementation"])))
    if info.get("quota"):
        pairs.append(("Quota", [quota_text(name, item) for name, item in sorted(info["quota"].items())]))
    if info["approvals"]:
        pairs.append(("Approved", ", ".join(f"{kind} {when(at)}" for kind, at in info["approvals"].items())))
    if info["stopped"]:
        pairs.append(("Stopped", info["stopped"]))
    changes = info.get("baseline_changes")
    if changes:
        pairs.append(("Baseline", baseline_text(changes)))
    if info["needs_approval"] and (not changes or changes["action"] == "approve_baseline"):
        pairs.append(("Approve", f"the {info['needs_approval']}"
                      + ("" if info["needs_approval"] == "new baseline" else " are waiting for you"
                         if info["needs_approval"] == "extra model calls" else " is waiting for you")))
    step = info["next"]
    commands = ["Type " + cmd for cmd in step["commands"]] if step.get("requires_limit") else step["commands"]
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


def task_list(root, cfg, local):
    """One entry per known task, from the task registrations and the saved state. No model. Git is only read,
    for completed tasks, to see whether the candidate is already a commit."""
    entries = []
    for key, task in cfg["tasks"].items():
        data = State(local / task["id"], task).data
        planned = has_plan(cfg, data)
        entries.append({"id": task["id"], "status": headline(data, planned=planned, root=root, task_id=task["id"]),
                        "stage": data["stage"],
                        "now": current_step(data, planned), "priority": task.get("priority"),
                        "kind": task.get("kind"), "title": task_title(root, task, data)})
    return sorted(entries, key=lambda e: (e["stage"] == "COMPLETED", e["priority"] or "P9", e["id"]))


def quota_section(local):
    """The latest reported quota per provider across all tasks of this checkout; empty when none reported."""
    latest = checkout_quota(local)
    if not latest:
        return ""
    return "\n".join(["Quota", *("  " + quota_text(name, latest[name]) for name in sorted(latest))])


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


def changes(diff_text):
    """Files and line counts of a unified diff, read from its hunk headers: language-agnostic and exact."""
    files, current, old_left, new_left, previous = [], None, 0, 0, ""
    for line in diff_text.split("\n"):
        if old_left or new_left:
            if line.startswith("\\"):
                continue
            if line.startswith("+"):
                current["added"] += 1
                new_left -= 1
            elif line.startswith("-"):
                current["removed"] += 1
                old_left -= 1
            else:
                old_left, new_left = old_left - 1, new_left - 1
        elif line == "new file mode 100644" and (header := re.fullmatch(r"diff --git a/(.*) b/\1", previous)):
            current = {"path": header[1], "added": 0, "removed": 0, "new": True}
            files.append(current)
        elif line.startswith("+++ ") and previous.startswith("--- "):
            new = previous[4:] == "/dev/null"
            name = (line[4:] if line[4:] != "/dev/null" else previous[4:]).split("\t")[0]
            current = {"path": re.sub(r"^[ab]/", "", name), "added": 0, "removed": 0, "new": new}
            files.append(current)
        elif current and (match := re.match(r"@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@", line)):
            old_left = int(match.group(1) or 1)
            new_left = int(match.group(2) or 1)
        previous = line
    return files


def changes_text(files, derived=None, *, colour=False):
    """The files the writers changed, then, per entry, the files a project command wrote under a line that names it."""
    derived = derived or {}
    every = [*files, *(item for items in derived.values() for item in items)]
    if not every:
        return ["no file changes"]
    total = (f"{len(every)} file{'s' * (len(every) != 1)}, +{sum(f['added'] for f in every)} "
             f"-{sum(f['removed'] for f in every)}")
    width = max(len(printable(f["path"])) for f in every)

    def row(f):
        name = printable(f["path"])
        shown = ui.path(name) if colour else name
        return shown + " " * (width - len(name)) + f"  +{f['added']} -{f['removed']}" + ("  (new file)" if f["new"] else "")

    return [total, *(row(f) for f in files),
            *(line for name, items in derived.items()
              for line in (f"Written by {printable(name)} (derived):", *("  " + row(f) for f in items)))]


def derived_groups(data):
    """The derived files of a candidate by the entry that wrote each, in path order."""
    groups = {}
    for path, name in sorted((data.get("derived") or {}).items()):
        groups.setdefault(name, []).append(path)
    return groups


def candidate_text(data, diff, *, colour=False):
    """changes_text of a candidate diff, with the derived files apart from the files the writers changed."""
    owners = data.get("derived") or {}
    files, derived = [], {}
    for item in changes(diff):
        if item["path"] in owners:
            derived.setdefault(owners[item["path"]], []).append(item)
        else:
            files.append(item)
    return changes_text(files, derived, colour=colour)


def candidate(flow):
    """The candidate diff and whether it is the verified one. None when nothing has been proposed yet."""
    data = flow.data
    if not writer_edits(data):
        return None
    if "exported_diff" in data and data.get("verified_candidate") == flow.candidate_hash():
        return {"verified": True, "diff": flow.read_artifact(data["exported_diff"])}
    return {"verified": False, "diff": flow.diff_text()}


def source_moved(flow):
    """Whether a file the candidate changes is no longer as in the approved baseline. The diff of a candidate that
    is not verified is made against the source of today, so its line counts would then not be the candidate's."""
    before = flow.data.get("baseline", {}).get("manifest", {})
    missing = {"kind": "M", "sha256": sha(b"")}
    return any(entry != before.get(name, missing)
               for name, entry in read_manifest(flow.root, flow.data.get("edits") or {})[1].items())


def measured_candidate(flow):
    """The candidate for a report, and why there is none to measure."""
    found = candidate(flow)
    if found and not found["verified"] and source_moved(flow):
        return None, "the source of these files changed after the baseline"
    return found, "no candidate yet"


def source_changes(before, after):
    """What differs between two source manifests, as (letter, path) in path order."""
    result = []
    for name in sorted(set(before) | set(after)):
        if name not in before:
            result.append(("A", name))
        elif name not in after or after[name]["kind"] == "M":
            if before[name]["kind"] != "M":
                result.append(("D", name))
        elif before[name] != after[name]:
            result.append(("M", name))
    return result


def latest_gates(data, candidate_hash):
    latest = {}
    for gate in data.get("gates", []):
        if gate.get("candidate") == candidate_hash:
            # Only a GREEN that lacks a RED test has this record, so a later run of the checks replaces it.
            if gate.get("evidence") != latest.get("RED-IN-GREEN", {}).get("evidence"):
                latest.pop("RED-IN-GREEN", None)
            latest[gate["gate"]] = gate
    return latest


def outcome(gate):
    """passed, failed, or not run for a check that never started and says why."""
    return "passed" if gate["passed"] else "not run" if gate.get("reason") else "failed"


def gate_lines(gates):
    """One line per build check, with the per-file whitespace checks counted as one."""
    lines, whitespace = [], []
    for gate in gates:
        if gate["gate"].startswith("DIFF-"):
            whitespace.append(gate["passed"])
            continue
        tests = f" ({gate['tests']} tests)" if type(gate.get("tests")) is int else ""
        lines.append(f"{gate['gate']} {outcome(gate)}{tests}")
    if whitespace:
        lines.insert(0, f"whitespace {'passed' if all(whitespace) else 'failed'} ({len(whitespace)} files)")
    return lines


def returned_text(review):
    returned = review.get("returned_verdict")
    return f" (reviewer returned {returned}; every finding is a note)" if returned else ""


def note_lines(title, review):
    """The kept notes of a review, one indented line each: cleaned first, then redacted."""
    found = review.get("findings") or []
    if not found:
        return []
    clean = lambda text: redact("".join(c if c.isprintable() else "?" for c in str(text)))
    whole = [f"  cut texts are whole in {findings_record(review)} of the task's folder"] if any_cut(found) else []
    return [f"{title} ({len(found)}):", *("  - " + clean(shown_finding(item)) for item in found), *whole]


def review_lines(data, binding):
    """The final-approval lines about the reviews: the verdicts, what a reviewer returned, and the kept notes."""
    review, security = data["final_review"], data.get("security_final_review") or {}
    secured = "security_review" in binding
    line = f"Final review: {review['verdict']}" + returned_text(review)
    if secured:
        line += " · security review APPROVED" + returned_text(security)
    return [line, *note_lines("Notes from the final review", review),
            *(note_lines("Notes from the security review", security) if secured else [])]


def test_update_lines(root, updates, before_red=()):
    """Each approved change of existing test lines as a diff with its reason, whole: what is read is what is made.
    before_red: the changes the engine makes before RED, each said to be the test that must fail before the fix."""
    lines = []
    for number, item in enumerate(updates, start=1):
        before = safe_path(root, item["path"]).read_bytes().decode()
        after = with_test_updates(item["path"], before, [item])
        diff = list(difflib.unified_diff(before.split("\n"), after.split("\n"), n=3, lineterm=""))[2:]
        lines += [f"{number}. {item['path']}: {item['reason']}",
                  *("   " + "".join(c if c.isprintable() or c == "\t" else "?" for c in line) for line in diff)]
        if item in before_red:
            lines.append("   Made before RED: this changed test must fail before the fix, then pass with it.")
        elif item.get("phase") == "before_green":
            lines.append("   Made before GREEN, after any RED check.")
    return lines


def mention_lines(flow):
    """Files the specification names outside the approved scope, for the scope approval. Nothing when there are none."""
    files = scope_mentions.outside_scope(flow)
    if not files:
        return []
    lines = [f"{scope_mentions.shown(path)} is named by the specification but not in the scope; "
             f"{scope_mentions.writable_answer(flow.cfg, path)}" for path in files[:scope_mentions.LIMIT]]
    if len(files) > scope_mentions.LIMIT:
        lines.append(f"and {len(files) - scope_mentions.LIMIT} more")
    lines.append(f"To go on: edit the task text and refine again ({command(flow, 'refine', live=True)}) so the scope "
                 "includes it, or approve if the file is only mentioned and stays unchanged.")
    return lines


def approval_summary(flow, kind, binding, *, verbose=False, calls=None, auto_lines=False, colour=False):
    """What the owner is about to approve, in words, built from the binding that will be stored.

    calls: the model calls a scope approval also says yes to, as the caller will count them.
    Returns None when the summary cannot be made to match the binding; the caller then declines.
    """
    data, task = flow.data, flow.task
    name = f"{task['id']} · {task_title(flow.root, task, data)}".rstrip(" ·")
    file_name = ui.path if colour else str
    show = command(flow, "show")
    updates = (binding.get("scope") or {}).get("test_updates") or []
    existing = ([f"Existing test lines that change ({len(updates)}). The engine makes exactly these, and no model changes "
                 "an existing test line:",
                 *test_update_lines(flow.root, updates, [item for item in updates if flow.made_before_red(item)])]
                if updates else [])
    if auto_lines and updates and kind == "baseline" and not verbose:
        # The owner has already accepted the automatic budget. Highlight the exact exceptions
        # while keeping the approved files and the size of the planned batch visible.
        scope = binding["scope"]
        paths = ", ".join(map(file_name, scope["test_files"] + scope["implementation_files"]))
        return "\n".join([f"{name} · {binding['pipeline']} · {binding['risk']} · {scope['verification']}",
                          f"Scope · {paths}", *mention_lines(flow), *existing,
                          f"Approving also says yes to these {len(calls)} model calls within the task limit."])
    if kind == "new source baseline":
        current = identity(flow.root, flow.cfg)
        if current["fingerprint"] != binding["source_fingerprint"] or current["commit"] != binding["baseline_commit"]:
            return None
        old = data.get("baseline", {})
        reasons = []
        if binding["policy_hash"] != data.get("policy_hash"):
            reasons.append("Verrun rules changed: a controller module that enforces approvals, a policy or "
                           "instruction file, or the gate and scope configuration.")
        if binding["task_hash"] != data.get("task_hash"):
            reasons.append("The specification changed.")
        if binding["baseline_commit"] != old.get("commit"):
            reasons.append(f"Git moved from commit {str(old.get('commit'))[:10]} to {binding['baseline_commit'][:10]}.")
        differing = source_changes(old.get("manifest", {}), current["manifest"])
        if differing:
            reasons.append(f"Source files in scope changed ({len(differing)}):")
            reasons += [f"  {letter} {path}" for letter, path in differing[:20]]
            if len(differing) > 20:
                reasons.append(f"  and {len(differing) - 20} more")
        if not reasons:
            reasons.append("The saved state no longer matched its recorded evidence.")
        kept = ["The refined specification and its scope, so no new refine call.",
                "Saved agent results are reused where their inputs are unchanged."]
        pairs = [("Why", ["An approval is tied to the exact source, specification and Verrun rules it was given for.",
                          *reasons]),
                 ("You approve", [f"The working tree as it is now as the new starting point: commit "
                                  f"{binding['baseline_commit'][:10]}, {len(current['manifest'])} files in scope.",
                                  f"Specification: {show}", *existing]),
                 ("Kept", kept),
                 ("Reset", "Earlier scope, plan and final approvals, plan reviews and candidate edits of this task."),
                 ("Then", "Planning starts from this baseline.")]
        heading = "New baseline approval"
    elif kind == "baseline":
        scope = binding.get("scope")
        pairs = [("Why", "Nothing is planned or written before you accept what the task is and which files it may touch.")]
        subject = [f"Specification: {flow.spec_path.relative_to(flow.root).as_posix()}  (read it: {show})"]
        if scope:
            proof = {"red": "new tests must fail before the fix (RED), then everything passes (GREEN)",
                     "green": "the full build passes (GREEN)",
                     "preserve": "preserve the baseline test inventory in GREEN. Any added tests must also pass "
                                 "on the original source"}
            subject += [f"Test files: {', '.join(map(file_name, scope['test_files'])) or 'none'}",
                        f"Implementation files: {', '.join(map(file_name, scope['implementation_files']))}",
                        "Verification: " + proof[scope["verification"]],
                        f"Risk {binding['risk']} · pipeline {binding['pipeline']} · "
                        + ("reviews by separate providers" if binding["review_independence"] == "provider"
                           else "reviews in separate sessions, not separate providers")]
        subject += mention_lines(flow)
        title = data.get("refinement", {}).get("title")
        if title:
            subject.append(f"Commit title: {title}")
        subject.append(f"Source: commit {binding['baseline_commit'][:10]} plus the working tree as it is now "
                       f"({len(data['baseline']['manifest'])} files in scope)")
        subject += existing
        after = (["The plan is drafted and reviewed independently.",
                  "You approve the plan before any code is written."] if flow.planned() else
                 [f"Pipeline {binding.get('pipeline', flow.pipeline)} has no plan stage: tests and the change are "
                  "written from this specification,",
                  "verified by the same build checks and reviewed independently.",
                  "This is the only approval before you approve the verified result."])
        pairs += [("You approve", subject), ("Kept", "No earlier approval is affected."), ("Then", after)]
        heading = "Scope approval"
    elif kind == "plan":
        plan = flow.read_artifact(data["plan"])
        reviews = data["reviews"].get(data.get("plan_review_round", "rereview"), {})
        roles = sorted(binding["re_reviews"])
        verdicts = [f"{role} {reviews[role]['verdict']}{returned_text(reviews[role])}" for role in roles]
        notes = [line for role in roles for line in (
            *([f"Report of the {role}: {flow.shown(reviews[role]['artifact']['path'])}"]
              if reviews[role].get("returned_verdict") else []),
            *note_lines(f"Notes from the {role}, which the writers get", reviews[role]))]
        pairs = [("Why", ["Tests and code are written only from a plan you have accepted.",
                          "The independent reviews approved exactly this plan."]),
                 ("You approve", [f"The plan, {len(plan.splitlines())} lines  (read it: {command(flow, 'show', '--plan')})",
                                  "Reviews: " + " · ".join(verdicts), *notes]),
                 ("Kept", f"Your scope approval of {when(data['approvals']['baseline']['at'])}."),
                 ("Then", ["Tests, RED check, implementation, GREEN check and final review run.",
                           "You approve the result before the task completes."])]
        heading = "Plan approval"
    else:
        diff = flow.read_artifact(data["exported_diff"])
        if data["exported_diff"]["sha256"] != binding["exported_diff"]:
            return None
        checks = gate_lines([gate for gate in latest_gates(data, binding["diff_hash"]).values()
                             if gate["gate"] != TESTS_FIRST])
        # RED ran on the tests alone, before the fix existed, so it belongs to an earlier candidate.
        if any("RED" in gate["gate"] and gate["passed"] for gate in data.get("gates", [])):
            checks.insert(0, "new tests failed before the fix (RED)")
        path = (flow.state.directory / data["exported_diff"]["path"]).relative_to(flow.root).as_posix()
        pairs = [("Why", ["The candidate passed the build checks and an independent review.",
                          "Approving completes the task. It does not apply anything to your working tree."]),
                 ("You approve", ["The verified candidate: " + candidate_text(data, diff)[0],
                                  *("  " + line for line in candidate_text(data, diff, colour=colour)[1:]),
                                  *(["Existing test lines changed as approved with the scope: "
                                     + ", ".join(dict.fromkeys(item["path"] for item in updates))] if updates else []),
                                  "Checks:", *("  " + line for line in checks or ["see the report"]),
                                  *review_lines(data, binding),
                                  f"See the diff: {command(flow, 'diff')}  (in your diff viewer: add --open)"]),
                 ("Kept", "Your scope and plan approvals." if flow.planned() else "Your scope approval."),
                 ("Then", f"The task is completed. Apply {file_name(path)} yourself when you want it.")]
        picked = chosen_for_you(flow)
        if picked:
            pairs.insert(2, ("Chosen for you", picked))
        heading = "Final approval"
    if calls is not None and kind in {"baseline", "new source baseline"}:
        count = f"{len(calls)} model call{'s' * (len(calls) != 1)}"
        pairs.insert(-1, ("Model calls", [f"Approving also says yes to these {count}, on your subscriptions:"
                                           if calls else "None are planned.",
                                           *("  " + line for line in calls_text(calls)),
                                           "The build checks, Git, reports and cleanup call no model. Any model call beyond "
                                           "these asks you first."]))
    tones = {label: (BOLD_YELLOW if label == "You approve" else BOLD) for label, _ in pairs} if colour else None
    lines = [f"{heading} · {name}", *rows(pairs, tints=tones)]
    if verbose:
        lines += ["", "Exact identity stored with the approval:", json.dumps(binding, indent=2)]
    return "\n".join(lines)


def approved_text(flow, kind):
    """The confirmation printed after an approval was stored."""
    record = flow.data["approvals"].get("baseline" if kind in {"baseline", "new source baseline"} else kind)
    label = {"baseline": "scope", "new source baseline": "new baseline", "plan": "plan",
             "final": "final candidate"}[kind]
    kept = [name for key, name in (("baseline", "scope"), ("plan", "plan"))
            if key in flow.data["approvals"] and name != label and kind != "new source baseline"]
    return (f"Approved: {label} for {flow.task['id']} at {when(record['at'])}."
            + (f" Still valid: {' and '.join(kept)} approval." if kept else ""))


def measurements(flow, info):
    """The task's measurements for comparing Verrun versions, from the same state as the report."""
    return benchmark(flow.data, info["timing"], measured_candidate(flow)[0], flow.cfg["file_rules"], changes)


def learning_text(text):
    """Keep a reviewer's proposal inert in the Markdown report."""
    return re.sub(r"([\\`*_{}\[\]()<>#+!|~&:=-])", r"\\\1", redact(text))


def chosen_for_you(flow):
    """The choices the refiner made for the person, from the Uncertainties section of the specification.

    Read each time they are shown. Redacted and made printable before the cut, so a cut cannot leave half a secret.
    At most chosen.LIMIT entries; when there are more, a last line counts the rest and names the show command."""
    try:
        spec = flow.spec_path.read_text(encoding="utf-8")
    except (OSError, ValueError):
        return []
    found = chosen.entries(spec)
    picked = ["".join(c if c.isprintable() else "?" for c in redact(entry))[:chosen.WIDTH]
              for entry in found[:chosen.LIMIT]]
    if len(found) > chosen.LIMIT:
        picked.append(f"and {len(found) - chosen.LIMIT} more: {command(flow, 'show')}")
    return picked


def report_markdown(flow, info, *, verbose=False):
    data = flow.data
    lines = [f"# {info['id']} · {info['title']}".rstrip(" ·"), "",
             f"- **Status:** {info['status']}",
             *(f"- **{label}:** {value}" for label, value in timing_rows(info["timing"])),
             f"- **Pipeline:** {info['pipeline']} ({info['review_independence']} review independence)"]
    if adopted := data.get("adoption"):
        lines.append(f"- Manual proposal from `{adopted['commit']}` · previous attempt in `{adopted['archive']}`")
    if info["stopped"]:
        lines.append(f"- **Stopped:** {info['stopped']}")
    lines.append(f"- **Next:** {info['next']['text']}")
    lines += [f"  - `{item}`" for item in info["next"]["commands"]]
    lines += ["", "## Progress", ""]
    if info["now"] is None:
        lines.append(f"All {len(info['done'])} steps are done.")
    else:
        lines += [f"- Done: {', '.join(info['done']) or 'nothing yet'}", f"- Now: {info['now']}",
                  f"- Left: {', '.join(info['left']) or 'nothing'}"]
    found, unmeasured = measured_candidate(flow)
    if not found and data.get("edits"):
        lines += ["", "## Candidate changes (not verified yet)", "", f"Line counts: not measured, {unmeasured}."]
    if found:
        lines += ["", "## Candidate changes" + ("" if found["verified"] else " (not verified yet)"), "",
                  "| File | Added | Removed |", "| --- | ---: | ---: |"]
        owners = data.get("derived") or {}
        lines += [f"| `{f['path']}` | {f['added']} | {f['removed']} |" for f in changes(found["diff"])
                  if f["path"] not in owners]
        for name in dict.fromkeys(owners.values()):
            lines += ["", f"### Derived files ({printable(name)})", "", "| File | Added | Removed |",
                      "| --- | ---: | ---: |"]
            lines += [f"| `{printable(f['path'])}` | {f['added']} | {f['removed']} |" for f in changes(found["diff"])
                      if owners.get(f["path"]) == name]
        lines += ["", f"See them: `{command(flow, 'diff')}`"]
    pending = [item for item in data.get("learning_candidates", []) if item["status"] == "pending"]
    if pending:
        lines += ["", "## Learning candidates (pending)", "",
                  "These suggestions await your decision. Verrun has not changed AGENTS.md.", ""]
        for item in pending:
            lines.append(f"- **{learning_text(item['title'])}** — {learning_text(item['rule'])}")
    picked = chosen_for_you(flow)
    if picked:
        lines += ["", "## Chosen for you", "", *(f"- {learning_text(item)}" for item in picked)]
    usage = info["model_calls"]
    lines += ["", "## Model calls", "",
              f"{usage['total']} made, {usage['reused_results']} avoided by reusing saved results.", ""]
    if data.get("runs"):
        lines += ["| Stage | Role | Provider / model | Seconds | Result |", "| --- | --- | --- | ---: | --- |"]
        lines += [f"| {r['stage']} | {r['role']} | {r['provider']} / {r.get('model') or r['requested_model']} | "
                  f"{r.get('seconds') or 0:.0f} | {r.get('failure_kind') or r.get('failure') or r.get('verdict', '')} |"
                  for r in data["runs"]]
    lines += ["", "## Measurements", "", *benchmark_lines(measurements(flow, info), unmeasured)]
    lines += ["", "## Build checks", ""]
    if data.get("gates"):
        lines += ["| Check | Result | Tests | Evidence |", "| --- | --- | ---: | --- |"]
        lines += [f"| {g['gate']} | {outcome(g)} | "
                  f"{g['tests'] if type(g.get('tests')) is int else ''} | {g.get('evidence', '')} |"
                  for g in data["gates"]]
    else:
        lines.append("None run yet.")
    if shown := info.get("tests_before_implementation"):
        lines += ["", f"- **New tests before implementation:** {tests_first_text(shown)}"]
    if info.get("recheck"):
        lines += ["", f"- **Build checked again:** {learning_text(info['recheck'])}"]
    lines += ["", "## Approvals", ""]
    if data["approvals"]:
        lines += [f"- {APPROVAL_NAMES.get(kind, kind)} · {when(item['at'])} · {approval_actor(item.get('actor', ''))}"
                  for kind, item in data["approvals"].items()]
    else:
        lines.append("None yet.")
    lines += ["", "## History", ""]
    lines += [f"- {when(e['at'])} · {e['to']} · {e['note']}" for e in data["events"]]
    if verbose:
        lines += ["", "## Technical details", "", "```json",
                  json.dumps({**technical(flow), "approvals": {k: v["binding"] for k, v in data["approvals"].items()}},
                             indent=2), "```"]
    return "\n".join(lines) + "\n"
