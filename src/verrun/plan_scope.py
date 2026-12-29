"""Give a planner the approved file operations, and each plan outside them one bounded correction."""
from copy import deepcopy
import json

from . import call_budget, progress
from .core import Blocked
from .intake import PLAN_FILES
from .log_safety import redact_history
from .providers import redact
from .workflow_steps.plan_correction import FRESH_PLAN, NEW_BASELINE, PlanFacts, decide

REPAIR = "plan_scope_repair"  # the plan the last correction was asked for, saved when that call starts
UNRESOLVED = "unresolved"     # in it, once the answer has come and does not fit the scope either
PLANNING = {"PLANNING": ("plan", "planner"), "CHANGES_REQUIRED": ("consolidate", "orchestrator")}
# How a stop for a plan begins when it was saved without that mark, by an engine that did not have it.
STOPPED_PLAN = ("The plan declares ", "The declared plan operation ", "A repaired plan must declare ",
                "OpenAPI contracts require a modify plan ")


class PlanConflict(Blocked):
    """A plan that is stopped before any review. `reason` is the conflict alone, without the ways on."""

    def __init__(self, reason, *ways):
        super().__init__(" ".join([reason, "No review was started.", *(way for way in ways if way)]))
        self.reason = reason


def operations(flow):
    """Group the actual write grant by operation. Read access alone never enters these groups."""
    manifest = flow.data.get("baseline", {}).get("manifest", {})
    updated = flow.updated_paths()
    groups = {}
    for key, existing in (("implementation_files", "modify"), ("test_files", "add_tests")):
        for path in flow.task.get(key) or ():
            change = "create" if manifest.get(path, {}).get("kind", "M") == "M" else existing
            if change == "add_tests" and path in flow.task.get("delete_files", ()):
                change = "change_tests"
            groups.setdefault(change, []).append(path)
            if change == "add_tests" and path in updated:
                groups.setdefault("change_tests", []).append(path)
    return groups


def schema(flow):
    """One branch per operation, including only its paths. An empty array still permits SCOPE_REQUIRED."""
    definition = deepcopy(PLAN_FILES)
    options = []
    for change, paths in operations(flow).items():
        option = deepcopy(definition["items"])
        option["properties"]["path"]["enum"] = paths
        option["properties"]["change"]["enum"] = [change]
        options.append(option)
    if options:
        definition["items"] = options[0] if len(options) == 1 else {"anyOf": options}
    else:
        definition["maxItems"] = 0
    return definition


def misplaced(flow, files):
    """The declared entries that no approved operation covers."""
    groups = operations(flow)
    return [entry for entry in files or () if entry["path"] not in groups.get(entry["change"], ())]


def conflict(flow, item, strict=False, way=""):
    """The stop this plan meets before any review, or None when it fits the approved scope. Nothing is changed.

    strict: an automatic run also refuses a wrong operation on an approved file. A person's run has never stopped
    for that alone, so nobody is asked for a model call because of it. way: see PlanRound.check_plan."""
    files = item.get("plan_files")
    text = flow.read_artifact(item["artifact"]) if files is None else ""
    try:
        flow.check_plan(text, files, way)
    except PlanConflict as stop:
        return stop
    if strict and misplaced(flow, files):
        return PlanConflict("The declared plan operation does not match the approved file.", way)
    return None


def facts(flow, stage, role, *, corrected, saved=False):
    """What stands between a plan outside the scope and its correction, for `decide`. Read and never asked."""
    return PlanFacts(conflict=True, saved=saved, corrected=corrected,
                     counted=bool(flow.has_approval("baseline") and flow.data.get("model_calls") is not None),
                     unknown_outcome=bool(call_budget.recorded_starts(flow)[1]),
                     next_call=call_budget.next_call(flow, stage, role))


def was_corrected(flow, item):
    """Whether this very plan has had its correction, with an answer that did not fit the scope either."""
    record = flow.data.get(REPAIR) or {}
    return bool(record.get(UNRESOLVED) and record["rejected"]["sha256"] == item["artifact"]["sha256"])


def repair(flow, item, stage, role, context):
    """Let the planner correct a plan outside the approved scope once, before it is saved as the plan.

    Every run comes here while the task still is at its planning stage. The correction is an ordinary model call: the
    ledger asks the owner, refuses it or charges it. A no, a refusal or an interruption leaves the plan's answer saved
    and its correction unused, so a resume goes on from here. Never derive a grant from the rejected plan: only the
    planner's SCOPE_REQUIRED and the owner's yes add a file. The source checks and every review still apply.
    """
    stop = conflict(flow, item, flow.auto)
    if stop is None:
        (flow.data.get(REPAIR) or {}).pop(UNRESOLVED, None)
        return item
    rejected = json.dumps(misplaced(flow, item.get("plan_files")), ensure_ascii=False)
    context = {**(context or {}), "Plan correction": flow.wording(
        "plan-scope-repair", rejected=rejected, plan=flow.read_artifact(item["artifact"]))}
    saved = flow.saved_call(stage, role, flow.model_for(role), {**flow.binding(diff=False), "stage": stage}, (),
                            context)[3]
    step = decide(facts(flow, stage, role, corrected=was_corrected(flow, item), saved=saved))
    if step == NEW_BASELINE:
        if flow.auto:
            raise stop
        return item  # the same stop follows at PLAN_READY
    another = ("The planner has had its one correction of this plan. For a new plan, run "
               f"resume {flow.task['id']} --retry-agent.")
    if step == FRESH_PLAN:
        raise conflict(flow, item, flow.auto, another)
    if not saved:
        flow.keep_round(1 + len(flow.review_roles()))
        progress.say("[VERRUN] The plan does not fit the approved scope. The planner can correct it once before "
                     "review: within the scope, or with a precise request for additional scope.")
    corrected = flow._invoke(stage, role, context=context, rejected_plan=item["artifact"], because=(
        redact(" ".join(redact_history(stop.reason).split()))[:300]
        + " The planner corrects the plan, or asks you for the exact addition"))
    stop = (conflict(flow, corrected, flow.auto, another) if corrected.get("plan_files") else
            PlanConflict("A repaired plan must declare its files before review.", another))
    if stop is None:
        return corrected
    flow.data[REPAIR] = {"stage": stage, "rejected": item["artifact"], UNRESOLVED: True}
    flow.state.save()
    raise stop


def waiting(flow):
    """The first plan as an earlier engine saved it at PLAN_READY, when the scope stops it there, or None.

    That engine checked a person's plan only once it was saved, where no stage calls the planner again. A revised plan
    is left alone: it replaced the plan and the reviews its own answer was made from."""
    data = flow.data
    if (data.get("resume_stage") != "PLAN_READY" or data.get("review_round") != "review"
            or data.get("plan_revisions") or not data.get("plan")):
        return None
    item = {"artifact": data["plan"], "plan_files": flow.declared_files()}
    return item if conflict(flow, item) else None


def reopen(flow):
    """Before a resume: send such a plan back to planning, where its saved answer is read again and corrected."""
    if not waiting(flow) or saved_step(flow) == NEW_BASELINE:
        return
    flow.data.pop("plan")
    flow.data.pop("plan_files", None)
    flow.data["resume_stage"] = "PLANNING"
    flow.write_context()


def saved_step(flow, reason=None):
    """The step for the plan an interrupted task was stopped for, as the status words it, or None without one."""
    if item := waiting(flow):
        return decide(facts(flow, "plan", "planner", corrected=was_corrected(flow, item)))
    call, unresolved = PLANNING.get(flow.data.get("resume_stage")), (flow.data.get(REPAIR) or {}).get(UNRESOLVED)
    if call and (unresolved or (reason or "").startswith(STOPPED_PLAN)):
        return decide(facts(flow, *call, corrected=bool(unresolved)))
    return None
