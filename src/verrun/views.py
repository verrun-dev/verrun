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

from . import budget_hint, call_budget, chosen, commit, criteria, delivery, status_views
from .cli import cli
from .core import Blocked, VerrunError, INTERRUPTED, State, engine_argv, identity, json_sha, sha
from .display import effort_text
from .intake import planned_pipeline
from .policy.owner_review import owner_review_only
from .progress import BOLD, BOLD_CYAN, BOLD_RED, BOLD_YELLOW, cut_command, printable
from . import plan_scope, scope_mentions, ui
from .providers import effort_of, redact
from .quality import red_command, required
from .rules import blocking_findings, candidate_digest, shown_finding
from .metrics import benchmark, benchmark_lines, checkout_quota, latest_quota, tokens
from .timing import read_timing
from .call_budget import REFUSED_BATCH
from .finding_routing import implementation_findings, test_writer_first
from .verification import TESTS_FIRST

# Keep the same view functions available to the CLI, controller and existing callers.
from .candidate_views import (candidate, candidate_text, changes, changes_text, derived_groups, gate_lines,
                              latest_gates, measured_candidate, note_lines, outcome, returned_text, review_lines,
                              source_changes, source_moved, test_update_lines)
from .stop_notes import stop_reason
from .task_views import approvals, next_steps, operator_status, stop_decisions
from .workflow_steps import model_roles
from .task_views.next_steps import AUTOMATIC, BY_OWNER, DRIFT, FRESH_ANSWER, LIMIT_STOPS, LIVE, NO_NEW_CORRECTION, is_drift, limit_stop, one_line, pending_approval, stopped_reason
from .task_views.stop_decisions import (ASKS_ANEW, ASKS_ANEW_END, REPLAYS, WRONG_LINES, WRONG_LINES_END,
                                        asks_again, quota_returned, requires_cross_provider)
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
    if stage == "FINAL_APPROVAL_REQUIRED" and "final_review" not in data:
        return "Candidate verified, waiting for your review and approval"
    return WORKING[stage]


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
    if (data["stage"] == "FINAL_APPROVAL_REQUIRED" and "final_review" not in data
            or data.get("approvals", {}).get("final", {}).get("binding", {}).get("final_review_skipped")):
        steps.remove("Final review")
    current = current_step(data, planned)
    if current is None:
        return steps, None, []
    index = steps.index(current)
    return steps[:index], current, steps[index + 1:]


def roles_for(flow, stage):
    """The roles that make the next model call, empty when the next step is a build check or the owner's."""
    if stage in model_roles.PLAN_REVIEW_STAGES:
        return flow.review_roles()
    data = getattr(flow, "data", {})
    if stage == "FINAL_REVIEW" and owner_review_only(getattr(flow, "cfg", {}), data):
        return []
    if stage == "REFINED" and data.get("refinement", {}).get("outcome", "ready") != "ready":
        return []
    rules = getattr(flow, "cfg", {}).get("file_rules")
    security = getattr(flow, "security_review", None)
    return model_roles.next_roles(
        stage, planned=stage not in {"REFINED", "PLANNING"} or flow.planned(),
        security=stage == "FINAL_REVIEW" and callable(security) and bool(security()),
        pending_implementation=bool(data.get("pending_implementation")),
        security_approved=model_roles.security_approved(data),
        scope=data.get("refinement") if rules else None, file_rules=rules,
    )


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
    if owner_review_only(flow.cfg, flow.data):
        roles.remove("code_reviewer")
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


def next_step(flow, attention=None, *, changes=None):
    """What the owner does next: one sentence and the exact commands, most useful first.

    A command that calls a model comes after ./verrun setup while this project lacks a consent it needs.
    """
    return next_steps.with_setup_first(
        following(flow, attention, changes=changes),
        needs_setup=bool(live_flags(flow)),
        launcher=cli(),
    )


def _crashes_for(flow):
    state = getattr(flow, "state", None)
    directory = getattr(state, "directory", None)
    if not isinstance(directory, Path):
        return ()
    try:
        return call_budget.recorded_starts(flow)[1]
    except (OSError, ValueError, KeyError, TypeError):
        return ()


def _plan_step_for(flow, reason):
    """The run's own decision for a plan outside the scope. A state that cannot be read gives no advice from it."""
    try:
        return plan_scope.saved_step(flow, reason)
    except (Blocked, OSError, ValueError, KeyError, AttributeError, TypeError):
        return None


class StopFacts(next_steps.StopFacts):
    """stop_decisions.Stop as a saved task has it, wired to views' budget and crash readers."""

    def __init__(self, data, attention=None, *, flow=None, approval=None, following=None):
        super().__init__(data, attention, flow=flow, approval=approval, following=following,
                         budget_reader=budget_stop, crashes_reader=_crashes_for,
                         active_reader=lambda d: read_timing(d, None)["activity"] == "working",
                         plan_reader=_plan_step_for)

    @cached_property
    def saved_missing_title(self):
        """Only advise a new call if the last refused answer is still in this task's cache."""
        runs = self._data.get("runs") or []
        directory = getattr(getattr(self._flow, "state", None), "directory", None)
        if not runs or not isinstance(directory, Path):
            return False
        last = runs[-1]
        if (not isinstance(last, dict) or last.get("stage") != "refine" or last.get("failure") != self.reason
                or last.get("unfinished") or not last.get("artifact_directory")):
            return False
        report = f"{last['artifact_directory']}/report.md"
        cache = directory / "deliverables"
        if cache.is_symlink():
            return False
        for path in cache.glob("*.json"):
            try:
                if path.is_symlink() or not path.is_file():
                    continue
                saved = json.loads(path.read_text())
                result = saved["result"]
                if (saved["artifact"]["path"] == report and result["stage"] == "refine"
                        and result["task_id"] == self.task_id and result["verdict"] == "DELIVERED"
                        and isinstance(result["refinement"], dict)
                        and not isinstance(result["refinement"].get("title"), str)
                        and saved["digest"] == json_sha(result)):
                    return True
            except (OSError, ValueError, KeyError, TypeError, RecursionError):
                continue
        return False


def writer_retry_step(flow, stop=None):
    """Only offer a fresh answer when the engine's own stop says a plain resume would repeat the saved one."""
    stop = stop or StopFacts(flow.data, flow=flow)
    can_recheck = False
    if stop_decisions.replayed_answer(stop) == "writer_or_recheck":
        try:
            can_recheck = flow.recheck_refusal() is None
        except (Blocked, KeyError, OSError):
            can_recheck = False
    return next_steps.writer_retry_step(
        stop, cmd=lambda *args, **kw: command(flow, *args, **kw), can_recheck=can_recheck,
    )


def independent_quota_advice(flow, latest, spent, now):
    """Keep the configured roles. A refusal before the call names the provider in the stop event."""
    return next_steps.independent_quota_step(
        providers=flow.cfg["providers"], latest=latest, spent=spent, now=now,
        label=stopped_reason(flow.data).removesuffix(": quota"),
        cmd=lambda *args, **kw: command(flow, *args, **kw), format_epoch=epoch,
    )


def quota_advice(flow):
    """An earlier refusal may be from a different task, even before this task made a call."""
    spent = stop_decisions.last_quota_failure(flow.data.get("runs", []))
    latest = checkout_quota(flow.state.directory.parent)
    now = int(time.time())
    if requires_cross_provider(flow.cfg, flow.pipeline):
        return independent_quota_advice(flow, latest, spent, now)
    return next_steps.quota_step(
        cross_provider=False, providers=flow.cfg["providers"], latest=latest, spent=spent, now=now,
        label=stopped_reason(flow.data).removesuffix(": quota"),
        cmd=lambda *args, **kw: command(flow, *args, **kw), format_epoch=epoch,
    )


def baseline_step(flow, changes=None):
    """A changed source, specification or rule set: inspect, refine again, or approve the new baseline."""
    return next_steps.baseline_step(
        changes or baseline_changes(flow), cmd=lambda *args, **kw: command(flow, *args, **kw),
    )


def stage_step(flow):
    """Nothing stands in the way: what the stage the task is at asks of the owner."""
    diff_path = None
    if flow.data["stage"] == "COMPLETED":
        diff_path = (flow.state.directory / "candidate.diff").relative_to(flow.root).as_posix()
    if flow.data["stage"] == "COMPLETED" and getattr(flow, "integrating", False):
        return {"text": "The queue verifies each commit before integrating it on the private branch.",
                "commands": [command(flow, "diff")]}
    step = next_steps.stage_step(
        flow.data, planned=lambda: flow.planned(),
        cmd=lambda *args, **kw: command(flow, *args, **kw),
        delivery_reader=lambda: delivery_lookup(flow),
        diff_path=diff_path, patch_step=commit.patch_next_step,
    )
    if (flow.data["stage"] == "REFINED"
            and flow.data.get("refinement", {}).get("outcome") == "needs_clarification"
            and (reader := getattr(flow, "split_advice", None)) and (advice := reader())):
        return {**step, "text": f"{advice}. {step['text']}"}
    return step


def following(flow, attention, *, changes=None):
    """The next step as every client shows it. stop_decisions names it; next_steps words it."""
    stop = StopFacts(flow.data, attention, flow=flow)
    return next_steps.following_step(
        stop,
        cmd=lambda *args, **kw: command(flow, *args, **kw),
        planned_fn=lambda: planned_pipeline(flow.cfg),
        baseline_fn=lambda: baseline_step(flow, changes),
        quota_fn=lambda: quota_advice(flow),
        raise_fn=lambda hint: raise_limit(flow, hint),
        limit_fn=lambda: limit_next(flow),
        retry_fn=lambda facts: writer_retry_step(flow, facts),
        stage_fn=lambda: stage_step(flow),
    )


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
    resolved = next_steps.resolve_status_state(
        data, attention=attention, settled=settled, is_delivered=bool(delivered(data)),
        changes_reader=lambda: baseline_changes(flow),
        timing_reader=read_timing,
        next_reader=lambda ch: next_step(flow, attention, changes=ch),
        status_cmd=command(flow, "status"),
        stop_code_reader=stop_code,
    )
    changes, timing, following = resolved["changes"], resolved["timing"], resolved["following"]
    waiting, label = resolved["waiting"], resolved["label"]
    def _used_calls(flow):
        directory = getattr(getattr(flow, "state", None), "directory", None)
        if isinstance(directory, Path):
            return flow.calls_made()
        return len(flow.data.get("runs", []))

    active = timing["activity"] == "working" and data["stage"] not in {"COMPLETED", "CANCELLED"}
    next_round = next_round_budget(
        flow,
        stop_code=resolved["stop_code"],
        stopped=resolved["stopped"],
        used=_used_calls(flow),
        active=active,
    )
    stopped_text = resolved["stopped"] or ""
    replayed = (
        bool(stop_decisions.replayed_answer(StopFacts(data, attention, flow=flow, approval=waiting, following=following)))
        if data["stage"] == "BLOCKED"
        else False
    )
    op_status = operator_status.derive_operator_status(
        operator_status.OperatorFacts(
            task_id=flow.task["id"],
            stage=data["stage"],
            activity=timing["activity"],
            stop_code=resolved["stop_code"],
            next_round_reason=next_round.reason,
            needs_approval=waiting,
            has_baseline_approval="baseline" in (data.get("approvals") or {}),
            refinement_outcome=(data.get("refinement") or {}).get("outcome"),
            baseline_action=(changes or {}).get("action") if isinstance(changes, dict) else None,
            model_calls=len(data.get("runs", [])),
            unknown_outcome=next_round.reason == "unknown_outcome",
            quota_stop=data["stage"] == "BLOCKED" and stop_reason({"note": stopped_text}) == "quota",
            replayed_answer=replayed,
            extra_calls_waiting=(
                next_round.reason == "extra_calls"
                or waiting == "extra model calls"
                or bool(budget_hint.EXTRA_CALLS.match(stopped_text))
            ),
            available=True,
        )
    )
    stamp = commit.strictness_receipt(data, flow.cfg, read_artifact=lambda info: flow.read_artifact(info))
    return {
        "status_version": 1,
        **({"strictness": stamp} if stamp else {}),
        "operator_status": op_status,
        **({"baseline_changes": changes} if changes else {}),
        "stop_code": resolved["stop_code"],
        "next_round": next_round.to_dict(),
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
        "token_usage": status_views.provider_token_summary(data.get("runs", []), tokens(data.get("runs", []))),
        "quota": latest_quota(data.get("runs", [])),
        "stopped": printable(resolved["stopped"]),
        "approvals": {APPROVAL_NAMES.get(kind, kind): item.get("at") for kind, item in data["approvals"].items()},
        "needs_approval": waiting,
        "next": following,
        "tests_before_implementation": tests_first_status(data),
        **binary_checks(data),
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


def binary_checks(data):
    """Only show evidence for the latest GREEN attempt on the verified candidate."""
    from .verification import jvm_abi
    digest = data.get("verified_candidate")
    if not digest:
        return {}
    gates = [g for g in data.get("gates", []) if g.get("candidate") == digest and
             str(g.get("evidence")).startswith("green-evidence-")]
    results = {g["gate"]: {"proof": g["binary_evidence"], "candidate": digest, "evidence": g["evidence"]}
               for g in gates if jvm_abi.valid(g.get("binary_evidence")) and g.get("passed") is True
               and g.get("evidence") == gates[-1]["evidence"]}
    return {"binary_checks": results} if results else {}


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
        **binary_checks(data),
    }


def limit_next(flow):
    """Offer a single targeted correction only for a review of this verified candidate."""
    review = flow.review_at_limit()
    on_verified = bool(review and review["candidate"] == flow.data.get("verified_candidate") == flow.candidate_hash())
    return next_steps.limit_step(
        flow.data, review_on_verified=on_verified, cmd=lambda *args, **kw: command(flow, *args, **kw),
    )


def mixed_round(flow, review):
    """Whether a final review that asks for changes sends both writers: the same routing as Workflow.correction."""
    blocking = blocking_findings(review)
    flagged, updated = bool(review.get("test_changes")), flow.updated_paths()
    return bool(blocking and flow.test_route() and test_writer_first(flow.task, blocking, flagged, updated)
                and implementation_findings(flow.task, blocking, guess=flagged, updated=updated))


def calls_needed(flow):
    """Calls still needed, including required reviews. Only a matching saved round is exact."""
    return call_estimate(flow)[0]


def next_round_budget(flow, *, stop_code=None, stopped=None, used=None, active=False):
    """Typed summary of the next complete round, shared by status JSON and ReadOnlyController."""
    data = flow.data
    stage = effective_stage(data)
    if used is None:
        used = flow.calls_made()
    needed, refused = call_estimate(flow)
    if needed is None:
        try:
            if not roles_for(flow, stage):
                needed = 0
        except (Blocked, KeyError, AttributeError, TypeError):
            pass
    batch = data.get(REFUSED_BATCH)
    limit = (data.get("autonomy") or {}).get("limit")
    if limit is None and isinstance(batch, dict):
        limit = batch.get("limit")
    # spend saves only *extra* calls, while keep_limit saves a whole round.
    # Reuse the terminal's binding checks before counting the reserved tail.
    extra = None
    request = budget_hint.EXTRA_CALLS.match(stopped or "")
    if request and batch is None:
        # Manual refusal records the extra count alone. Other stages' grants cannot cover it.
        needed, extra = None, int(request.group(1))
    elif request and isinstance(batch, dict):
        allowance = data.get("model_calls")
        hint = budget_hint.stop(stopped, used, limit, lambda: (needed, refused), batch)
        if (refused and hint and hint.cap is not None and "reserved" in batch
                and isinstance(allowance, dict) and call_budget.unstarted(allowance) == hint.reserved):
            needed, extra = hint.needed, hint.needed - hint.reserved
        else:
            needed = None
    purpose = budget_hint.round_purpose(
        [{"stage": stage_name} for stage_name in _round_stages(flow, stage)]
    )
    unknown_outcome = False
    if not active and data.get("stage") not in {"COMPLETED", "CANCELLED"}:
        unknown_outcome = stop_decisions.unclarified_unknown_outcome(
            data, crashes=_crashes_for(flow), reason=stopped,
        )
    return budget_hint.compute_round_budget(
        stage=stage,
        used=used,
        allowance=data.get("model_calls"),
        needed=needed,
        limit=limit,
        stop_code=stop_code,
        stopped=stopped,
        purpose=purpose,
        active=active,
        unknown_outcome=unknown_outcome,
        extra_override=extra,
    )


def _round_stages(flow, stage):
    if stage == "IMPLEMENTATION":
        correcting = flow.data.get("corrections", 0) > 0 or flow.review_corrections()
        return ("correct", "final-review") if correcting else ("implement",)
    mapping = {
        "REFINING": ("refine",),
        "PLANNING": ("plan",),
        "PLAN_READY": ("review",),
        "PLAN_REVIEW": ("rereview" if flow.data.get("review_round") == "rereview" else "review",),
        "CHANGES_REQUIRED": ("consolidate", "rereview"),
        "TEST_IMPLEMENTATION": ("tests", "correct", "final-review") if flow.data.get("pending_implementation") else ("tests",),
        "FINAL_REVIEW": ("final-review",),
    }
    return mapping.get(stage, ())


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
            needed = 3 + (1 if flow.security_review() else 0)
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
    flags = getattr(flow, "auto_flags", None)
    return next_steps.raise_limit_step(stop, cmd=lambda *args: command(flow, *args),
                                       flags=flags() if flags else ("--auto",))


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
    """The last block of a stop: rows of (label, sentences, commands, tone)."""
    return next_steps.build_stop_block(
        info, safe_reader=lambda: safe_text(flow), launcher=cli(), setup=setup,
        budget_fallback=lambda reason, total: budget_action(flow, reason, total),
    )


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


def approval_summary(flow, kind, binding, *, verbose=False, calls=None, auto_lines=False, colour=False, ask_at=()):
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
    if auto_lines and not ask_at and updates and kind == "baseline" and not verbose:
        return approvals.automatic_scope(flow, name, binding, calls, existing, file_name=file_name,
                                         mention_lines=mention_lines)
    if kind == "new source baseline":
        current = identity(flow.root, flow.cfg)
        if current["fingerprint"] != binding["source_fingerprint"] or current["commit"] != binding["baseline_commit"]:
            return None
        heading, pairs = approvals.new_baseline(data, binding, current, show, existing)
    elif kind == "baseline":
        heading, pairs = approvals.scope(flow, binding, show, existing, file_name=file_name,
                                         mention_lines=mention_lines, ask_at=ask_at)
    elif kind == "plan":
        heading, pairs = approvals.plan(flow, binding, command=command, ask_at=ask_at)
    else:
        diff = flow.read_artifact(data["exported_diff"])
        if data["exported_diff"]["sha256"] != binding["exported_diff"]:
            return None
        heading, pairs = approvals.final(flow, binding, diff, updates, command=command, file_name=file_name,
                                         colour=colour)
        picked = chosen_for_you(flow)
        if picked:
            pairs.insert(2, ("Chosen for you", picked))
        pairs.insert(-2, ("Criteria", criteria.shown(flow, binding, show)))
    if calls is not None and kind in {"baseline", "new source baseline"}:
        pairs.insert(-1, approvals.model_calls(calls, calls_text(calls), automatic=flow.auto,
                                               bounds=budget_hint.task_call_bounds(flow)))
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
