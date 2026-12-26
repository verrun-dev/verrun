"""Human-readable views of a task: status, next step, approval summaries, change overviews, the report.

Read-only. Every view is built from the task state the controller itself uses, and an approval summary
is built from the exact binding that is stored when the owner approves. The text and the --json form
come from the same dictionary. Outside the policy hash: wording never touches an approval.
"""
from functools import cached_property
import json
import re
import shlex

import subprocess
import time

from pathlib import Path

from . import budget_hint, call_budget, chosen, commit, delivery
from .cli import cli
from .core import Blocked, VerrunError, INTERRUPTED, State, engine_argv, identity, sha
from .display import effort_text
from .progress import BOLD, BOLD_CYAN, BOLD_RED, BOLD_YELLOW, cut_command, printable
from . import scope_mentions, ui
from .providers import effort_of, redact
from .quality import red_command, required
from .rules import blocking_findings, candidate_digest, shown_finding
from .metrics import benchmark, benchmark_lines, checkout_quota, latest_quota
from .timing import read_timing
from .workflow import (REFUSED_BATCH, TESTS_FIRST, implementation_findings, requires_cross_provider,
                       test_writer_first)

# Keep the same view functions available to the CLI, controller and existing callers.
from .candidate_views import (candidate, candidate_text, changes, changes_text, derived_groups, gate_lines,
                              latest_gates, measured_candidate, note_lines, outcome, returned_text, review_lines,
                              source_changes, source_moved, test_update_lines)
from .task_views import approvals, stop_decisions
from .task_views.stop_decisions import (ASKS_ANEW, ASKS_ANEW_END, REPLAYS, WRONG_LINES, WRONG_LINES_END,
                                        asks_again, quota_returned)
from .status_views import (QUOTA_WINDOWS, baseline_text, duration, epoch, list_text, quota_text, rows, status_text,
                           step_commands, stop_block_text, tests_first_text, timing_rows, when)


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
        step = {**step, "text": step["text"] + f" First give this project your consent: {cli()} setup.",
                "commands": [f"{cli()} setup", *step["commands"]]}
    return step


FRESH_ANSWER = {
    "refinement": ("The saved refinement proposed a change of existing test lines that was refused. Request a fresh "
                   "refinement with a new model call."),
    "writer": "Read the writer's report, then request a fresh answer with a new model call.",
    "approved_lines": ("Read the writer's report. Only you can correct the specification and approve the baseline "
                       "again. If the approved lines are right, request a fresh writer answer with a new model call."),
    "refused_again": ("The writer sent a refused proposal again. Read the reason, then request a fresh answer with a "
                      "new model call."),
}


class StopFacts:
    """stop_decisions.Stop as a saved task has it. A fact is read when a decision first asks for it, so a decision
    that is not reached reads nothing. flow: for the facts of an interrupted task. approval and following: for
    stop_code, which is given the approval the task waits for and the step that was advised."""

    def __init__(self, data, attention=None, *, flow=None, approval=None, following=None):
        self.attention, self.approval = attention, approval
        self._data, self._flow, self._following = data, flow, following

    @property
    def stage(self):
        return self._data["stage"]

    @property
    def resume_stage(self):
        return self._data.get("resume_stage")

    @cached_property
    def reason(self):
        return stopped_reason(self._data)

    @property
    def task_id(self):
        return self._flow.task["id"]

    @property
    def hand_delivered(self):
        return isinstance(self._data.get("delivered_by_hand"), dict)

    @property
    def drift(self):
        return is_drift(self._data, self.attention)

    @property
    def pending_scope(self):
        return bool(self._data.get("pending_scope"))

    @cached_property
    def limit(self):
        if not limit_stop(self._data):
            return None
        return "plan" if stopped_reason(self._data).startswith("Plan") else "correction"

    @cached_property
    def budget(self):
        return budget_stop(self._flow, self.reason or "", self._flow.calls_made())

    @property
    def requires_limit(self):
        return bool(self._following and self._following.get("requires_limit"))

    @cached_property
    def unknown_outcome(self):
        crashes = ()
        state = getattr(self._flow, "state", None)
        directory = getattr(state, "directory", None)
        if isinstance(directory, Path):
            try:
                crashes = call_budget.recorded_starts(self._flow)[1]
            except (OSError, ValueError, KeyError, TypeError):
                crashes = ()
        return stop_decisions.unclarified_unknown_outcome(self._data, crashes=crashes, reason=self.reason)

    @cached_property
    def failure_origin(self):
        cfg = getattr(self._flow, "cfg", None)
        if not isinstance(cfg, dict):
            cfg = {}
        providers = tuple(cfg.get("providers") or ())
        quality = cfg.get("quality") if isinstance(cfg.get("quality"), dict) else {}
        check_names = tuple(
            item["name"] for group in ("checks", "prepare", "derived")
            for item in (quality.get(group) or ())
            if isinstance(item, dict) and isinstance(item.get("name"), str)
        )
        return stop_decisions.timeout_origin(
            self._data, stage=self.stage, resume_stage=self.resume_stage, reason=self.reason,
            providers=providers, check_names=check_names, unknown_outcome=self.unknown_outcome,
        )


def writer_retry_step(flow, stop=None):
    """Only offer a fresh answer when the engine's own stop says a plain resume would repeat the saved one.

    stop_decisions.replayed_answer recognises the stop; the command is built here, never taken from the note. It is
    advice only: nothing runs and no approval is given.
    """
    kind = stop_decisions.replayed_answer(stop or StopFacts(flow.data, flow=flow))
    if kind is None:
        return None
    if kind == "writer_or_recheck":
        try:
            if flow.recheck_refusal() is None:
                return {"text": "Choose one. Recheck the same candidate or request a fresh writer answer.",
                        "commands": [command(flow, "resume", "--recheck", live=True),
                                     command(flow, "resume", "--retry-agent", live=True)]}
        except (Blocked, KeyError, OSError):
            pass  # Without a matching candidate, only offer a fresh answer.
        kind = "writer"
    return {"text": FRESH_ANSWER[kind], "commands": [command(flow, "resume", "--retry-agent", live=True)]}


def independent_quota_advice(flow, latest, spent, now):
    """Keep the configured roles. A refusal before the call names the provider in the stop event."""
    label = stopped_reason(flow.data).removesuffix(": quota")
    choice, reset = stop_decisions.independent_quota(flow.cfg["providers"], latest, spent, now, label)
    reason = "This pipeline requires cross-provider review. Keep the configured providers."
    if choice == "lifted":
        return {"text": f"{reason} The reported limit has lifted. Resume with the current roles.",
                "commands": [command(flow, "resume", live=True)]}
    advice = (f"Wait until {epoch(reset)}, then check status again." if choice == "wait_until" else
              "Wait for quota to return. Check the provider before resuming with the current roles.")
    return {"text": f"{reason} {advice}", "commands": [command(flow, "status")]}


def quota_advice(flow):
    """An earlier refusal may be from a different task, even before this task made a call."""
    spent = stop_decisions.last_quota_failure(flow.data.get("runs", []))
    latest = checkout_quota(flow.state.directory.parent)
    now = int(time.time())
    if requires_cross_provider(flow.cfg, flow.pipeline):
        return independent_quota_advice(flow, latest, spent, now)
    available, resets = stop_decisions.other_providers(flow.cfg["providers"], latest, spent, now)
    if available:
        return {"text": "The provider ran out of quota. Continue on a signed-in provider with available quota.",
                "commands": [command(flow, "resume", "--provider", name, live=True) for name in available]}
    until = f" until {epoch(min(resets))}" if resets else " for quota to return"
    return {"text": f"No alternative provider is available. Wait{until}, then check status again.",
            "commands": [command(flow, "status")]}


def baseline_step(flow, changes=None):
    """A changed source, specification or rule set: inspect, refine again, or approve the new baseline."""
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


def stage_step(flow):
    """Nothing stands in the way: what the stage the task is at asks of the owner."""
    data = flow.data
    stage = data["stage"]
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




def following(flow, attention, *, changes=None):
    """The next step as every client shows it. stop_decisions names it; its wording and commands are made here."""
    stop = StopFacts(flow.data, attention, flow=flow)
    step = stop_decisions.advised_step(stop)
    if step == "finished_by_hand":
        return {"text": "Finished by hand. Nothing more to run.", "commands": [command(flow, "report")]}
    if step == "baseline":
        return baseline_step(flow, changes)
    if step == "scope_extension":
        return {"text": "Review the additional scope, then resume the saved work.",
                "commands": [command(flow, "approve"), command(flow, "resume", live=True)]}
    if step == "attention":
        return {"text": "Resolve this, then look at the task again.", "commands": [command(flow, "status")]}
    if step == "quota":
        return quota_advice(flow)
    if step == "refine":
        return {"text": "Fix what stopped it, then refine the request against the repository (one model call).",
                "commands": [command(flow, "refine", live=True)]}
    if step == "raise_limit":
        return raise_limit(flow, stop.budget)
    if step == "limit":
        return limit_next(flow)
    if step == "fresh_answer":
        return writer_retry_step(flow, stop)
    if step in {"resume", "fix_and_resume"}:
        text = ("Continue from the saved checkpoint." if step == "resume"
                else "Fix what stopped it, then continue from the saved checkpoint.")
        return {"text": text, "commands": [command(flow, "resume", live=True)]}
    return stage_step(flow)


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
    return stop_decisions.stop_code(StopFacts(data, attention, approval=approval, following=following))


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


def raise_limit(flow, stop):
    """The step for a used-up call limit. Only the owner raises it, so the command is typed, with a number."""
    return {"text": stop.explanation(), "requires_limit": True,
            "commands": [command(flow, "resume", "--auto", "--max-calls", "N")]}


def budget_action(flow, reason, total):
    stop = budget_stop(flow, reason or "", total)
    if stop:
        return raise_limit(flow, stop)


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
    text, commands = following["text"], step_commands(following)
    first = ("YOUR DECISION" if waiting else "STOPPED", BOLD_YELLOW if waiting or stage == "PAUSED" else BOLD_RED)
    return [(first[0], [f"{info['id']} · {shown}"], [], first[1]),
            ("SAFE", [safe_text(flow)], [], BOLD),
            ("NEXT", [text], commands, BOLD_CYAN)]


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
        return approvals.automatic_scope(flow, name, binding, calls, existing, file_name=file_name,
                                         mention_lines=mention_lines)
    if kind == "new source baseline":
        current = identity(flow.root, flow.cfg)
        if current["fingerprint"] != binding["source_fingerprint"] or current["commit"] != binding["baseline_commit"]:
            return None
        heading, pairs = approvals.new_baseline(data, binding, current, show, existing)
    elif kind == "baseline":
        heading, pairs = approvals.scope(flow, binding, show, existing, file_name=file_name,
                                         mention_lines=mention_lines)
    elif kind == "plan":
        heading, pairs = approvals.plan(flow, binding, command=command)
    else:
        diff = flow.read_artifact(data["exported_diff"])
        if data["exported_diff"]["sha256"] != binding["exported_diff"]:
            return None
        heading, pairs = approvals.final(flow, binding, diff, updates, command=command, file_name=file_name,
                                         colour=colour)
        picked = chosen_for_you(flow)
        if picked:
            pairs.insert(2, ("Chosen for you", picked))
    if calls is not None and kind in {"baseline", "new source baseline"}:
        pairs.insert(-1, approvals.model_calls(calls, calls_text(calls)))
    return approvals.render(heading, name, pairs, binding, verbose=verbose, colour=colour)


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
