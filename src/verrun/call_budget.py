"""Planned calls, owner approval and limits on the calls a workflow can start."""
import json

from .core import Blocked, INTERRUPTED, assigned_role
from .providers import effort_of


class Unauthorized(Blocked):
    """A model call the owner has not said yes to. Nothing started, and the task waits at its checkpoint."""


class LimitReached(Unauthorized):
    """The next call would take the task past the --max-calls the owner typed. Nothing started."""

    def __init__(self, made, limit):
        super().__init__(f"Model call limit reached: {made} of {limit} used")
        self.made, self.limit = made, limit


# What a mixed final review leaves for the implementation writer once the test writer has corrected the tests.
PENDING_IMPLEMENTATION = "pending_implementation"
# The calls of a mixed round that --max-calls left no room for, and the candidate it was for.
REFUSED_BATCH = "refused_batch"
NO_CALL = "no model call is left"

# What each kind of model call is for, as the owner is told before it runs.
PURPOSE = {"refine": "turns your description into a specification and proposes the scope",
           "plan": "drafts the implementation plan", "review": "reviews the plan independently",
           "consolidate": "revises the plan from the reviews", "rereview": "reviews the revised plan independently",
           "tests": "writes the tests", "implement": "writes the change",
           "correct": "corrects the change", "final-review": "reviews the verified candidate independently"}


def call(flow, stage, role, model=None):
    """One model call as the owner is shown it before it runs."""
    model = model or flow.model_for(role)
    return {"stage": stage, "role": assigned_role(flow.cfg, flow.pipeline, role), "provider": model["provider"],
            "model": model["model"], "effort": effort_of(model), "purpose": PURPOSE.get(stage, stage)}


def planned_calls(flow):
    """The model calls from the scope approval to the final approval when nothing has to be done twice."""
    stages = []
    if flow.planned():
        stages.append(("plan", "planner"))
        stages += [("review", role) for role in flow.review_roles()]
    if flow.task.get("test_files"):
        stages.append(("tests", "test_writer"))
    stages.append(("implement", flow.implementation_role()))
    if flow.security_review():
        stages.append(("final-review", "security_reviewer"))
    stages.append(("final-review", "code_reviewer"))
    return [flow.call(stage, role) for stage, role in stages]


def grant(flow, calls):
    """The owner approved the scope after being shown these planned model calls: they may start, each once."""
    planned = {}
    for call in calls:
        planned[call["stage"]] = planned.get(call["stage"], 0) + 1
    prior = sorted(path.parent.name for path in flow.state.directory.glob("*/result.json"))
    flow.data["model_calls"] = {"planned": planned, "started": {}, "extra": 0}
    flow.data.pop("prior_model_runs", None)
    if prior:
        flow.data["prior_model_runs"] = prior
    flow.data.pop("extra_calls_by", None)
    flow.state.save()


def note_limit(flow):
    """Record the --max-calls of an automatic run. A higher one than before is a person raising it, and so is a
    first one after the scope was approved: until then the run had the default."""
    record, limit = flow.data.get("autonomy"), flow.call_limit
    if not isinstance(record, dict) or limit is None:
        return
    before = record.get("limit")
    if limit > before if before else flow.data["approvals"]:
        flow.note_intervention("raised_call_limit", f"--max-calls {limit}, before: {before or 'the default'}",
                               save=False)
    record["limit"] = limit


def recorded_stage_starts(flow):
    """Count unfinished crash records from the current grant so a crash after start is never forgotten."""
    prior = set(flow.data.get("prior_model_runs") or ())
    counts = {}
    for path in flow.state.directory.glob("*/result.json"):
        if path.parent.name in prior:
            continue
        try:
            record = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if not record.get("unfinished"):
            continue
        stage = record.get("stage")
        if isinstance(stage, str) and stage and stage != "refine":
            counts[stage] = counts.get(stage, 0) + 1
    return counts


def unclarified_crashes(flow):
    """Run directory names of interrupted calls with unknown outcome that the owner has not clarified."""
    clarified = set(flow.data.get("clarified_unfinished") or ())
    prior = set(flow.data.get("prior_model_runs") or ())
    found = []
    for path in sorted(flow.state.directory.glob("*/result.json")):
        name = path.parent.name
        if name in clarified or name in prior:
            continue
        try:
            record = json.loads(path.read_text())
        except (OSError, ValueError):
            found.append((name, "unknown"))
            continue
        if record.get("unfinished"):
            found.append((name, record.get("stage") or "unknown"))
    return found


def require_crashes_clarified(flow):
    """Never start a new charged model call after a crash with unknown outcome without explicit owner input."""
    crashes = unclarified_crashes(flow)
    if not crashes:
        return
    names = ", ".join(f"{stage} ({run})" for run, stage in crashes)
    confirm = getattr(flow, "confirm_crash", None)
    if not (confirm and confirm(crashes)):
        raise Unauthorized(
            f"An earlier model call was interrupted with unknown outcome: {names}. "
            "Clarify whether to continue before charging a new call."
        )
    recorded = list(flow.data.get("clarified_unfinished") or ())
    for run, _ in crashes:
        if run not in recorded:
            recorded.append(run)
    flow.data["clarified_unfinished"] = recorded
    flow.state.save()


def uncount_stage_start(flow, stage):
    """Roll back a pre-authorized start count when snapshot creation fails or a cached result is reused."""
    allowance = flow.data.get("model_calls")
    if allowance is None or stage == "refine":
        return
    with flow.counting:
        current = allowance["started"].get(stage, 0)
        if current <= 1:
            allowance["started"].pop(stage, None)
        else:
            allowance["started"][stage] = current - 1
        flow.state.save()


def beyond_approved(flow, calls, mixed=None, *, full_round=False):
    """The calls among `calls` that the owner has not said yes to, with the calls they bring with them, and the
    count of started calls per stage with `calls` in it. Nothing is changed or asked. mixed: whether the
    implementation writer follows the test writer; None reads it from the task. A full round already
    includes the writers and reviews, so do not append any calls to it."""
    allowance = flow.data["model_calls"]
    planned = allowance["planned"]
    on_disk = recorded_stage_starts(flow)
    started = {stage: max(allowance["started"].get(stage, 0), on_disk.get(stage, 0))
               for stage in set(allowance["started"]) | set(on_disk)}
    extra = []
    for call in calls:
        started[call["stage"]] = started.get(call["stage"], 0) + 1
        if started[call["stage"]] > planned.get(call["stage"], 0):
            extra.append(call)
    if extra and not full_round:
        if mixed is None:
            mixed = bool(flow.data.get(PENDING_IMPLEMENTATION))
        if (mixed and any(call["stage"] == "tests" for call in extra)
                and planned.get("correct", 0) - started.get("correct", 0) <= 0):
            # A mixed final review: the implementation writer follows the test writer in the same question.
            extra.append(flow.call("correct", flow.implementation_role()))
        if any(call["stage"] in {"correct", "tests", "implement"} for call in extra):
            reviews = [call for call in flow.planned_calls() if call["stage"] == "final-review"]
            left = planned.get("final-review", 0) - started.get("final-review", 0)
            extra += reviews[:max(0, len(reviews) - left)]
        if any(call["stage"] == "consolidate" for call in extra):
            reviews = [flow.call("rereview", role) for role in flow.review_roles()]
            left = planned.get("rereview", 0) - started.get("rereview", 0)
            extra += reviews[:max(0, len(reviews) - left)]
    return started, extra


def next_call(flow, stage, role, mixed=False):
    """What stands between the task and its next model call, read and never asked: "limit" when the typed
    --max-calls leaves no room for it, "owner" when it is beyond the approved calls and a person must say yes,
    and None when it starts by itself."""
    if flow.call_limit is not None and flow.calls_made() + 1 > flow.call_limit:
        return "limit"
    if flow.data.get("model_calls") is None:
        return None
    extra = flow.beyond_approved([flow.call(stage, role)], mixed)[1]
    if not extra:
        return None
    if flow.auto and flow.extra_allowed:
        # An automatic run that stops here stops on its limit when it has one, and for a person when it has none.
        return None if flow.extra_allowed(len(extra)) else "limit" if flow.call_limit is not None else "owner"
    return "owner"


def reserve_progress_calls(flow, mixed, found):
    """Approve the whole extra round up front without recording any unstarted call as made."""
    calls = [flow.call("tests", "test_writer")]
    if mixed:
        calls.append(flow.call("correct", flow.implementation_role()))
    calls.extend(call for call in flow.planned_calls() if call["stage"] == "final-review")
    flow.keep_round(len(calls), found)
    flow.spend(calls, "one extra correction after verified progress", reserve=True)


def unstarted(allowance):
    """The approved part of the budget still needed by the pipeline."""
    return sum(max(0, count - allowance["started"].get(stage, 0))
               for stage, count in allowance["planned"].items())


def save_refusal(flow, calls, used, reserved=0):
    """Record the decision, never grant a call. Missing evidence cannot support an exact hint."""
    data = flow.data
    stage = data["stage"]
    if stage in INTERRUPTED:
        stage = data.get("resume_stage", "BACKLOG")
    try:
        candidate = flow.candidate_hash()
    except (Blocked, KeyError):
        candidate = None
    data[REFUSED_BATCH] = {"stage": stage, "candidate": candidate, "calls": calls,
                           "used": used, "limit": flow.call_limit, "reserved": reserved}
    flow.state.save()


def spend(flow, calls, because=None, *, reserve=False):
    """Count model calls about to start against the ones the owner said yes to, stage by stage.

    A call that was not among them is put to the owner first, with the reason, and without a yes it
    does not start: a failed build, a refused proposal or a review that wants changes never buys a
    model call by itself. A correction changes the candidate, so the final review it will need again
    is asked about in the same question; a consolidation changes the plan, so its new reviews are too.
    """
    allowance = flow.data.get("model_calls")
    if allowance is None:  # the scope was approved before model calls were counted
        return
    require_crashes_clarified(flow)
    planned = allowance["planned"]
    started, extra = flow.beyond_approved(calls, full_round=reserve)
    if extra:
        approved = sum(planned.values()) - allowance["extra"]
        reason = because or next(
            (text.splitlines()[0][:200] for text in (flow.data.get("red_feedback") if calls[0]["stage"] == "tests"
                                                     else None, flow.data.get("correction_reason")) if text),
            "an earlier call did not give a result that could be used")
        if not flow.timer.confirm_extra_calls(lambda: flow.more_calls and flow.more_calls(extra, reason, approved)):
            if flow.auto and flow.call_limit is not None:
                used, reserved = flow.calls_made(), unstarted(allowance)
                if used + reserved + len(extra) > flow.call_limit:
                    save_refusal(flow, len(extra), used, reserved)
            else:
                flow.data.pop(REFUSED_BATCH, None)
            names = ", ".join(f"{call['stage']} by {call['role']} on {call['provider']}/{call['model']}"
                              for call in extra)
            raise Unauthorized(f"Waiting for your yes to {len(extra)} model call{'s' * (len(extra) > 1)} beyond "
                               f"the {approved} approved with the scope: {names}. Why: {reason}")
        for call in extra:
            planned[call["stage"]] = planned.get(call["stage"], 0) + 1
        allowance["extra"] += len(extra)
        by = flow.data.setdefault("extra_calls_by", {"owner": 0, "automatic": 0})
        who = "automatic" if flow.auto else "owner"
        by[who] = by.get(who, 0) + len(extra)
        # The round an --auto run allows itself within the limit it was given is the engine's own; a higher limit
        # is recorded by note_limit, and a yes typed to more calls is a person's.
        if not flow.auto:
            flow.note_intervention("raised_call_limit", f"{len(extra)} model call{'s' * (len(extra) > 1)} beyond "
                                   f"the {approved} approved with the scope", save=False)
    flow.data.pop(REFUSED_BATCH, None)
    if not reserve:
        allowance["started"] = started
    flow.state.save()


def calls_made(flow):
    """Model calls this task has started, each recorded by its result.json. Reused results are not calls."""
    return len(list(flow.state.directory.glob("*/result.json")))


def interrupted_calls(flow):
    """Calls whose record was never replaced by a result: the process ended while the model worked."""
    return sum(1 for path in flow.state.directory.glob("*/result.json")
               if json.loads(path.read_text()).get("unfinished"))


def keep_limit(flow, calls):
    """Refuse `calls` more when they would take the task past the typed --max-calls, before any of them starts."""
    if flow.call_limit is not None and (used := flow.calls_made()) + calls > flow.call_limit:
        if calls > 1:
            save_refusal(flow, calls, used)
        else:
            flow.data.pop(REFUSED_BATCH, None)
        raise LimitReached(used, flow.call_limit)


def keep_round(flow, calls, found=None):
    """Refuse a corrective round of `calls` model calls that does not fit under --max-calls, before any starts.

    The refusal is saved with the stage and the calls, so that the stop and the status name them. Without a
    typed limit nothing is refused, and an earlier refusal is dropped: it would name calls no round needs."""
    if flow.call_limit is None:
        flow.data.pop(REFUSED_BATCH, None)
        return
    try:
        flow.keep_limit(calls)
    except LimitReached as refusal:
        if calls == 1:
            save_refusal(flow, calls, refusal.made)
        if found is not None:
            flow.say_findings(found, NO_CALL)
        raise
    flow.data.pop(REFUSED_BATCH, None)  # a round that goes on is not refused
