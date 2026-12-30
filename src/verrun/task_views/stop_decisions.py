"""Why a task stopped and which way on is advised, as names: no wording and no command line.

`advised_step` names the step for a task, `stop_code` the stable reason every client reads. `after_stop` orders
the ways on for an interrupted task. `replayed_answer` recognises the engine's own stop notes that say a
plain resume would only replay a saved answer, and `independent_quota` and `other_providers` find the way
round a provider without quota. Each reads nothing but the facts it is handed: `Stop` names them, with
plain values for a test, and `views.StopFacts` reads the same ones from a saved task as they are asked for.

`views` words each name and builds its commands once, so the terminal, --json and the IDE give the same
advice. A new stop reason is one branch in `after_stop`, its code in `stop_code` when clients should tell
it apart, and its wording in `views.following`.
"""
from dataclasses import dataclass, replace
import shlex

from ..kernel import INTERRUPTED
from ..scope_advice import OVER_LIMIT
from ..stop_notes import LEGACY_TEST_UPDATE, MAX_AUTO_CONTINUATIONS, exhausted, stop_reason
from ..workflow_steps.plan_correction import CORRECTIONS, FRESH_PLAN

REPLAYS = "A resume replays this saved answer: add --retry-agent to ask again"  # the engine's own stop wording
TITLE_REQUIRED = "Invalid refinement title: a title is required"
RECHECK = ", or --recheck to build the same candidate"
WRONG_LINES = "The implementation writer says that a change of existing test lines approved with the scope is wrong ("
WRONG_LINES_END = " to ask the writer again."
ASKS_ANEW = " Another correction from here would only repeat it. To ask the writer anew: "
ASKS_ANEW_END = ". To change what is asked for, edit "
UNKNOWN_OUTCOME_PREFIX = "An earlier model call was interrupted with unknown outcome:"
REVIEW_FAILURE = "Independent reviews failed: "
STAGE_CALLS = {
    "REFINING": ("refine",),
    "PLANNING": ("plan",),
    "PLAN_READY": ("review", "rereview"),
    "PLAN_REVIEW": ("review", "rereview"),
    "CHANGES_REQUIRED": ("consolidate",),
    "TEST_IMPLEMENTATION": ("tests",),
    "IMPLEMENTATION": ("implement", "correct"),
    "FINAL_REVIEW": ("final-review",),
}
MODEL_STAGES = frozenset(STAGE_CALLS)
BUILD_STAGES = frozenset({"RED_VERIFICATION", "GREEN_VERIFICATION"})


INVALID_ANSWER_RETRY_STAGES = frozenset({
    "PLANNING", "CHANGES_REQUIRED", "PLAN_READY", "PLAN_REVIEW", "FINAL_REVIEW",
})
NEW_TEST_MISSING_EVIDENCE_PREFIXES = (
    "MISSING_EVIDENCE: no new test ran from ",
    "MISSING_EVIDENCE: no new test method confirmed for ",
    "MISSING_EVIDENCE: GREEN did not confirm the new test method ",
    "MISSING_EVIDENCE: GREEN did not confirm a new test method in ",
    "MISSING_EVIDENCE: GREEN did not confirm any executed new test in ",
    "MISSING_EVIDENCE: GREEN did not confirm a new test method for the proposed tests.",
)
TARGETED_GREEN_FAILURE_PREFIX = "TARGETED-GREEN reported "


def is_new_test_missing_evidence(reason):
    """True only for unambiguous new-test discovery failures, never integration or RED-IN-GREEN stops."""
    if not isinstance(reason, str):
        return False
    return reason.startswith(NEW_TEST_MISSING_EVIDENCE_PREFIXES)


def is_targeted_green_failure(reason):
    """True only for parsed TARGETED-GREEN assertion/error failures, never environment stops."""
    if not isinstance(reason, str):
        return False
    return reason.startswith(TARGETED_GREEN_FAILURE_PREFIX)


REFINEMENT_VALIDATION_OPENINGS = (
    "Invalid context input: ",
    "Invalid repository path",
    "Unsafe path",
    "Path is inside a folder listed in build_directories: ",
    "Writer path is outside allowed project inputs: ",
    "Invalid refinement ",
    "Invalid or oversized refined specification",
    "Refined specification ",
    "Refinement did not produce ",
    "Verification preserve ",
    "A refactoring that preserves behaviour ",
    "Selected pipeline does not exist",
    "Security work requires independent adversarial tests",
    "OpenAPI reference inputs are closed to writers",
    "OpenAPI edits require an existing contract in the source snapshot: ",
    "Test and production scope must be separate",
    "A ready specification requires ",
    "Test files need a check that reports tests:",
    "Test files must belong to a configured module",
    "RED requires ",
    "A characterisation suite requires ",
    "Cross-module RED ",
    "Integration test package must match its path: ",
    "RED suite ",
    "Characterisation suite ",
    "Test selector ",
    "Deliverable fields or task/input hashes differ",
    "Invalid agent verdict for this assignment",
    "Missing agent report",
    "Agent returned invalid report payload",
)


def is_recoverable_refinement_refusal(reason, code=None):
    """True for refinement validation refusals that may safely receive one automatic retry."""
    if not isinstance(reason, str) or not reason.strip():
        return False
    if (reason == TITLE_REQUIRED
            or reason.startswith(OVER_LIMIT)
            or reason.startswith("Selected pipeline does not satisfy the task risk:")
            or "credential-shaped" in reason.lower()
            or reason.startswith(("Cached deliverable digest differs", "Saved refusal no longer applies",
                                  "Source changed during execution", "Provider returned a different model"))
            or reason.startswith("Approving ")
            or reason.startswith("No profile configured")):
        return False
    if code in {"invalid_model_answer", "refinement_scope"} or " is written by derived " in reason:
        return True
    return reason.startswith(REFINEMENT_VALIDATION_OPENINGS)


SPECIFIC_STOP_CODES = frozenset({
    "configuration_required",
    "missing_evidence",
    "environment_failure",
    "baseline_failed",
    "outside_scope",
    "review_evidence",
    "invalid_model_answer",
    "model_unavailable",
    "authentication",
    "permission",
    "test_disputed",
    "test_source_missing",
    "candidate_test_disputed",
    "test_writer_disagrees",
})


def requires_cross_provider(cfg, pipeline):
    """A task-wide override assigns every remaining writer and reviewer to the same provider."""
    return cfg["pipelines"][pipeline].get("independence", "provider") == "provider"


@dataclass(frozen=True)
class Stop:
    """What the decisions here may know of a task. Each default reports nothing."""
    stage: str
    resume_stage: str | None = None  # the checkpoint an interrupted task goes on from
    reason: str | None = None        # the note of the event that stopped it
    task_id: str = ""
    hand_delivered: bool = False     # cancelled because the owner delivered the change by hand
    drift: bool = False              # the source, the specification or the rules changed after an approval
    pending_scope: bool = False      # a writer asked for more scope and the owner has not answered
    attention: str | None = None     # what a command found wrong before it started
    limit: str | None = None         # "correction" or "plan": blocked at that limit
    budget: object = None            # the call-limit stop of a paused task, when its note is one
    requires_limit: bool = False     # the step that was advised asks the owner for a higher call limit
    approval: str | None = None      # the approval the task waits for
    failure_origin: str | None = None  # "provider", "build", or "unknown" for a FAILED stop
    unknown_outcome: bool = False    # an interrupted model call has unknown outcome and is unclarified
    active_run: bool = False         # a live worker/controller owns this task right now
    saved_missing_title: bool = False  # the refused refinement is still available for replay
    event_code: str | None = None    # stable code persisted on the stopping event, when present
    plan_step: str | None = None     # plan_correction.decide for the plan this task was stopped for
    test_feedback_status: str | None = None  # available or used for this exact test candidate


def effective_reason_code(stop):
    """Resolve the stopping event's stable reason code, falling back to note text for older state.json."""
    if stop.stage not in INTERRUPTED:
        return None
    return stop_reason({"code": stop.event_code, "note": stop.reason})


def advised_step(stop):
    """The step advised for a task, by name. What needs the owner comes before how the run stopped.
    "stage": nothing stands in the way, and the task goes on from the stage it is at."""
    if stop.stage == "CANCELLED" and stop.hand_delivered:
        return "finished_by_hand"
    if stop.drift:
        return "baseline"
    if stop.pending_scope:
        return "scope_extension"
    if stop.attention:
        return "attention"
    if stop.stage in INTERRUPTED:
        return after_stop(stop)
    return "stage"


def after_stop(stop):
    """The way on for an interrupted task. The first that applies is the one advised."""
    stage = stop.stage
    if stage == "BLOCKED" and (stop.reason or "").endswith(": quota"):
        return "quota"
    if (stage == "BLOCKED" and stop.resume_stage == "IMPLEMENTATION" and not stop.event_code
            and (stop.reason or "").startswith(LEGACY_TEST_UPDATE) and not stop.unknown_outcome):
        return "legacy_test_update"
    if stage == "BLOCKED" and stop.resume_stage == "BACKLOG":
        return "refine"  # stopped before the request was refined: there is no checkpoint to resume from
    if (stage == "BLOCKED" and stop.resume_stage == "REFINING"
            and (stop.reason or "").startswith("Selected pipeline does not satisfy the task risk:")
            and not stop.unknown_outcome):
        return "planned_refinement"
    if stage == "PAUSED" and stop.budget:
        return "raise_limit"
    if (stage == "BLOCKED" and stop.resume_stage == "TEST_IMPLEMENTATION"
            and (effective_reason_code(stop) in {"red_limit", "test_writer_disagrees"} or replayed_answer(stop))
            and not stop.unknown_outcome):
        if stop.test_feedback_status == "available":
            return "test_feedback"
        if stop.test_feedback_status == "used":
            return "test_feedback_used"
    if stop.limit:
        return "limit"
    if replayed_answer(stop):
        return "fresh_answer"
    if (stage == "BLOCKED" and stop.resume_stage == "GREEN_VERIFICATION"
            and is_targeted_green_failure(stop.reason)):
        return "full_green"
    if stage == "BLOCKED":
        reason_code = effective_reason_code(stop)
        # The same decision as the run makes. A sign-in, a quota or a build that failed has its own way on.
        if reason_code in {"outside_scope", "other"} and stop.plan_step in CORRECTIONS:
            return "correct_plan"
        if reason_code in {"outside_scope", "other"} and stop.plan_step == FRESH_PLAN:
            return "fresh_plan"
        if reason_code in SPECIFIC_STOP_CODES:
            return reason_code
    return "resume" if stage in {"PAUSED", "CANCELLED"} else "fix_and_resume"


def stop_code(stop):
    """The stable reason for clients. The explanation and the commands are kept apart from it."""
    if stop.drift:
        return "baseline_changed"
    if stop.pending_scope:
        return "scope_extension"
    if stop.attention:
        return "attention"
    if stop.limit:
        return f"{stop.limit}_limit"
    if stop.requires_limit:
        return "call_limit"
    if stop.approval:
        return "approval"
    if stop.stage == "BLOCKED":
        reason_code = effective_reason_code(stop)
        if reason_code in SPECIFIC_STOP_CODES:
            return reason_code
    if stop.stage in INTERRUPTED:
        return stop.stage.lower()
    return None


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


def replayed_answer(stop):
    """Which saved answer a plain resume would only replay, read from the engine's own stop note, or None.

    "refinement": a refused change of existing test lines. "oversized_scope": the owner should split the task.
    "writer": a writer that proposed no change, and
    "writer_or_recheck" where the note also offers to build the same candidate again. "approved_lines": the
    writer calls lines approved with the scope wrong. "refused_again": a refused proposal was sent again.
    The stop is recognised by its exact wording and stage. A command in the note is checked, never used.
    """
    stage = stop.resume_stage
    if stop.stage != "BLOCKED" or stage not in {"REFINING", "IMPLEMENTATION", "TEST_IMPLEMENTATION"}:
        return None
    reason = stop.reason or ""
    if stage == "REFINING":
        if reason == TITLE_REQUIRED and stop.saved_missing_title:
            return "missing_title"
        if not reason.endswith(". " + REPLAYS):
            return None
        return "oversized_scope" if reason.startswith(OVER_LIMIT + ". ") else "refinement"
    if stop_reason({"note": reason}) == "writer_no_changes" and REPLAYS in reason:
        return "writer_or_recheck" if stage == "IMPLEMENTATION" and RECHECK in reason else "writer"
    if (stage == "IMPLEMENTATION" and reason.startswith(WRONG_LINES) and reason.endswith(WRONG_LINES_END)
            and asks_again(reason, stop.task_id, " --baseline, or ", WRONG_LINES_END)):
        return "approved_lines"
    if reason.startswith("No progress: ") and asks_again(reason, stop.task_id, ASKS_ANEW, ASKS_ANEW_END):
        return "refused_again"
    return None


def last_quota_failure(runs):
    """The latest call of this task that a provider refused for quota, or {}."""
    return max((run for run in runs if run.get("failure_kind") == "quota"),
               key=lambda run: run.get("finished_at", ""), default={})


def quota_returned(quota, failed_at, now):
    """A refusal without a known reset needs newer positive evidence before suggesting another call."""
    observed = quota.get("observed_at") or ""
    if quota.get("status") == "allowed":
        return observed > failed_at
    reset = quota.get("resets_at")
    return quota.get("status") == "rejected" and bool(reset) and reset <= now and observed >= failed_at


def independent_quota(providers, latest, spent, now, label):
    """For a pipeline that keeps its configured roles: ("wait_until", reset), ("lifted", None) or ("wait", None).

    label: the stop note without its ": quota". A refusal before the call names the provider there; after a
    call the provider is the one of the refused run."""
    before_call = label in providers
    quota = latest.get(label if before_call else spent.get("provider"), {})
    if reset := exhausted(quota, now):
        return "wait_until", reset
    if quota_returned(quota, "" if before_call else spent.get("finished_at") or "", now):
        return "lifted", None
    return "wait", None


def other_providers(providers, latest, spent, now):
    """The configured providers a task can go on with, sorted, and when the exhausted ones reset."""
    available, resets = [], []
    for name in sorted(providers):
        quota = latest.get(name, {})
        if lifts := exhausted(quota, now):
            resets.append(lifts)
            continue
        if name == spent.get("provider") and not quota_returned(quota, spent.get("finished_at") or "", now):
            continue
        available.append(name)
    return available, resets


def unclarified_unknown_outcome(data, *, crashes=(), reason=None):
    """True when a model call was interrupted with unknown outcome and has not been confirmed by the owner."""
    if crashes or (reason or "").startswith(UNKNOWN_OUTCOME_PREFIX):
        return True
    clarified = {name for name in (data.get("clarified_unfinished") or ()) if isinstance(name, str) and name}
    for run in data.get("runs") or ():
        if not isinstance(run, dict) or run.get("unfinished") is not True:
            continue
        artifact = run.get("artifact_directory")
        if not isinstance(artifact, str) or not artifact or artifact not in clarified:
            return True
    return False


def _review_failures(reason):
    """Read the failed slots and first error from workflow_reviews' shared-cause message."""
    if not reason.startswith(REVIEW_FAILURE):
        return (), reason
    names, _, failure = reason[len(REVIEW_FAILURE):].partition(": ")
    roles = names.split(", ")
    if len(roles) < 2 or not all(role.isidentifier() for role in roles):
        return (), ""
    return roles, failure


def timeout_origin(data, *, stage, resume_stage, reason, providers=(), check_names=(), unknown_outcome=False):
    """Classify a FAILED timeout stop as 'provider', 'build', or 'unknown' from structured facts only.

    A bare string ending in 'timeout' never proves a provider timeout on its own: it must match a completed,
    structured provider run record for the stopped stage with failure_kind == 'timeout'.
    """
    text = reason or ""
    if stage != "FAILED" or not text.endswith(": timeout"):
        return None
    if unknown_outcome:
        return "unknown"
    label = text[:-len(": timeout")].strip()
    checks = {"RED", "GREEN", *(name for name in (check_names or ()) if isinstance(name, str) and name)}
    if (resume_stage in BUILD_STAGES or label in checks or label.startswith("DIFF-")
            or label.endswith(("-RED", "-BASELINE", "-OTHER"))):
        return "build"
    allowed_stages = STAGE_CALLS.get(resume_stage)
    if not allowed_stages or not label:
        return "unknown"
    runs = data.get("runs") or ()
    if not runs or not isinstance(runs[-1], dict):
        return "unknown"
    last = runs[-1]
    if last.get("unfinished") or last.get("failure_kind") != "timeout":
        return "unknown"
    if last.get("stage") not in allowed_stages:
        return "unknown"
    provider = last.get("provider")
    if not isinstance(provider, str) or not provider or (providers and provider not in providers):
        return "unknown"
    roles, failure = _review_failures(text)
    if not failure or failure != last.get("failure"):
        return "unknown"
    if roles and last["stage"] not in {"review", "rereview", "final-review"}:
        return "unknown"
    # The local adapter reports its own label. Other providers include the requested slot.
    if provider == "local":
        return "provider" if failure == "local: timeout" else "unknown"
    source, _, slot = failure.removesuffix(": timeout").partition("/")
    if source != provider.upper() or not slot.isidentifier() or last.get("slot", slot) != slot:
        return "unknown"
    if roles and roles[0] != slot:
        return "unknown"
    return "provider"


OWNER_INTERRUPTS = ("Interrupted by owner", "Requested from terminal")


@dataclass(frozen=True)
class Continuation:
    """Whether a stop may continue without an owner decision, and on what exact condition.

    category:
      - "autonomous": may continue without new consent or extra calls beyond the approved allowance
      - "preapproved_budget": may continue only within a call ceiling the owner pre-approved
      - "owner_required": requires an explicit decision from the owner
    """
    category: str
    stop_code: str | None
    advised_step: str
    action: str | None
    condition: str


def continuation_decision(
    stop,
    *,
    calls_remaining_in_allowance=0,
    preapproved_extra_calls=0,
    calls_needed=None,
    auto_continuations_used=0,
    stage_retries_used=0,
    quota_state=None,
    consented_other_providers=(),
    cross_provider_required=True,
    max_auto_continuations=MAX_AUTO_CONTINUATIONS,
):
    """Pure classification of whether a stopped task may continue automatically.

    Hard invariants:
      - never passes or renews any approval (baseline, scope, plan, final, scope_extension)
      - never raises a correction, plan or model-call limit
      - never overrides an owner pause/cancel or a continuation/retry cap
      - never proposes retrying a build timeout, unidentified timeout or unknown-outcome interruption
    """
    code = stop_code(stop)
    step = advised_step(stop)

    def decide(category, action, condition):
        return Continuation(category, code, step, action, condition)

    # Hard owner boundaries come first.
    if stop.active_run:
        return decide("owner_required", None, "active_run_in_progress")
    if stop.stage == "CANCELLED" or step == "finished_by_hand":
        return decide("owner_required", None, "task_cancelled")
    if stop.drift:
        return decide("owner_required", None, "baseline_drift_requires_owner")
    if stop.pending_scope:
        return decide("owner_required", None, "scope_extension_requires_owner")
    if stop.attention:
        return decide("owner_required", None, "attention_requires_owner")
    if stop.approval or (stop.stage not in INTERRUPTED and step == "stage"):
        return decide("owner_required", None, "approval_never_automated")
    if stop.limit:
        return decide("owner_required", None, "limit_never_raised")
    if stop.stage == "PAUSED" and (stop.reason or "").startswith(OWNER_INTERRUPTS):
        return decide("owner_required", None, "owner_interrupted")
    if stop.unknown_outcome or (stop.reason or "").startswith(UNKNOWN_OUTCOME_PREFIX):
        return decide("owner_required", None, "unknown_outcome_requires_owner")
    # An explicit hard stop takes precedence over legacy text resembling a retryable error.
    if (stop.stage in {"BLOCKED", "PAUSED"} and stop.event_code
            and stop.event_code in {"unknown_outcome", "cancelled", "owner", "timeout", "process_error",
                                    "environment_failure", "configuration_required", "baseline_failed",
                                    "baseline_changed", "permission", "authentication", "model_unavailable",
                                    "test_disputed", "candidate_test_disputed", "test_source_missing",
                                    "test_writer_disagrees"}):
        return decide("owner_required", None, f"{stop.event_code}_requires_owner")
    if (stop.reason or "").startswith("Provider returned a different model"):
        return decide("owner_required", None, "model_identity_mismatch")
    if stop.stage == "PAUSED" and (stop.reason or "").startswith("Waiting for your yes to") and not stop.budget:
        return decide("owner_required", None, "extra_calls_declined_requires_owner")
    if stop.requires_limit and step != "raise_limit":
        return decide("owner_required", None, "call_ceiling_exceeded")
    counters = (auto_continuations_used, stage_retries_used, max_auto_continuations,
                calls_remaining_in_allowance, preapproved_extra_calls)
    if calls_needed is not None:
        counters += (calls_needed,)
    if any(type(value) is not int or value < 0 for value in counters):
        return decide("owner_required", None, "invalid_continuation_budget")
    if auto_continuations_used >= min(max_auto_continuations, MAX_AUTO_CONTINUATIONS):
        return decide("owner_required", None, "continuation_cap_reached")

    needed = 1 if calls_needed is None else calls_needed

    def retry(action, extra_action):
        if stage_retries_used:
            return decide("owner_required", None, "retry_already_used_for_stage")
        if 0 < needed <= calls_remaining_in_allowance:
            return decide("autonomous", action, "single_retry_within_allowance")
        if 0 < needed <= calls_remaining_in_allowance + preapproved_extra_calls:
            return decide("preapproved_budget", extra_action, "within_preapproved_call_ceiling")
        return decide("owner_required", None, "call_ceiling_exceeded")

    # Quota stops use only already-approved calls: either wait/resume when reset is known, or switch
    # to another consented provider when cross-provider independence is not required.
    if step == "quota":
        if quota_state == "wait_until":
            return decide("autonomous", "wait_for_quota", "quota_reset_known")
        if not 0 < needed <= calls_remaining_in_allowance:
            return decide("owner_required", None, "call_ceiling_exceeded")
        if quota_state == "lifted":
            return decide("autonomous", "resume_after_quota", "quota_lifted")
        if (quota_state == "wait" and cross_provider_required is False
                and consented_other_providers):
            return decide("autonomous", "switch_consented_provider", "consented_provider_available")
        return decide("owner_required", None, "quota_reset_unknown")

    # Recognised replayed-answer stops: at most one retry per stage/candidate.
    if step == "fresh_answer":
        kind = replayed_answer(stop)
        if kind == "missing_title":
            return decide("owner_required", None, "fresh_refinement_requires_owner")
        if kind == "oversized_scope":
            return decide("owner_required", None, "scope_split_requires_owner")
        if kind == "approved_lines":
            return decide("owner_required", None, "approved_lines_conflict")
        if kind == "writer_or_recheck" and calls_needed == 0 and stage_retries_used == 0:
            return decide("autonomous", "recheck_candidate", "zero_call_recheck")
        return retry("retry_agent_once", "retry_agent_with_preapproved_calls")

    # Bounded one-shot retries for completed calls with unusable answers or clear candidate/test defects.
    if stop.stage == "BLOCKED":
        reason_code = effective_reason_code(stop)
        if reason_code == "invalid_model_answer" and stop.resume_stage in INVALID_ANSWER_RETRY_STAGES:
            return retry("retry_invalid_answer_once", "retry_invalid_answer_with_preapproved_calls")
        if (stop.resume_stage == "GREEN_VERIFICATION" and is_new_test_missing_evidence(stop.reason)):
            return retry("correct_new_test_evidence_once", "correct_new_test_evidence_with_preapproved_calls")
        if (stop.resume_stage == "GREEN_VERIFICATION" and is_targeted_green_failure(stop.reason)):
            return retry("correct_targeted_green_once", "correct_targeted_green_with_preapproved_calls")
        if (stop.resume_stage == "REFINING"
                and is_recoverable_refinement_refusal(stop.reason, reason_code)):
            return retry("retry_refinement_once", "retry_refinement_with_preapproved_calls")

    # Budget/call-limit pauses: only allowed within a pre-approved extra-call ceiling.
    if step == "raise_limit" and stop.stage == "PAUSED":
        if calls_needed is not None and 0 < calls_needed <= preapproved_extra_calls:
            return decide("preapproved_budget", "consume_preapproved_calls", "within_preapproved_call_ceiling")
        return decide("owner_required", None, "call_ceiling_exceeded")

    # Interrupted calls, provider timeouts, build timeouts, unidentified timeouts and process errors
    # always require an owner decision at an interactive terminal (hard M6 / interruption rule).
    if stop.stage == "FAILED":
        failure = (stop.reason or "").rsplit(": ", 1)[-1]
        if failure == "timeout":
            if stop.resume_stage in BUILD_STAGES or stop.failure_origin == "build":
                return decide("owner_required", None, "build_timeout_requires_owner")
            if stop.failure_origin == "provider" and stop.resume_stage in MODEL_STAGES:
                roles, message = _review_failures(stop.reason)
                if not message:
                    return decide("owner_required", None, "unidentified_timeout_requires_owner")
                return decide("owner_required", None, "provider_timeout_requires_owner")
            return decide("owner_required", None, "unidentified_timeout_requires_owner")
        return decide("owner_required", None, "process_error_requires_owner")

    return decide("owner_required", None, "unclassified_stop_requires_owner")


def _clone_plain(value):
    if isinstance(value, dict):
        return {k: _clone_plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_clone_plain(v) for v in value]
    if isinstance(value, tuple):
        return tuple(_clone_plain(v) for v in value)
    return value


def _stale_refused_batch(task_data):
    batch = task_data.get("refused_batch")
    current = task_data.get("candidate_hash")
    if isinstance(batch, dict) and isinstance(current, str) and current:
        return batch.get("candidate") != current
    return False


def replay_scenarios(scenarios):
    """Deterministically replay synthetic stop scenarios with explicit clocks and structured facts.

    Each entry is a dict with 'name', 'stop' (a Stop), and optional 'options', 'task_data',
    'providers', 'check_names', 'crashes', 'active_run', and 'quota_context' (using explicit integer 'now').
    Never mutates input mappings and never consults the wall clock.
    """
    results = []
    for entry in scenarios:
        stop = entry["stop"]
        options = _clone_plain(dict(entry.get("options") or {}))
        task_data = _clone_plain(entry.get("task_data"))
        active = bool(entry.get("active_run") or stop.active_run)
        if task_data is not None and isinstance(task_data.get("timing"), dict) and task_data["timing"].get("active"):
            active = True
        stale_batch = False
        if task_data is not None or entry.get("crashes"):
            task_data = task_data or {}
            stale_batch = _stale_refused_batch(task_data)
            unknown = unclarified_unknown_outcome(
                task_data, crashes=tuple(entry.get("crashes") or ()), reason=stop.reason,
            ) or stop.unknown_outcome
            origin = timeout_origin(
                task_data, stage=stop.stage, resume_stage=stop.resume_stage, reason=stop.reason,
                providers=tuple(entry.get("providers") or ()), check_names=tuple(entry.get("check_names") or ()),
                unknown_outcome=unknown,
            )
            if stop.failure_origin and stop.failure_origin != origin and origin != "build":
                origin = "unknown"
            stop = replace(stop, failure_origin=origin, unknown_outcome=unknown, active_run=active)
        elif active != stop.active_run:
            stop = replace(stop, active_run=active)
        quota_ctx = _clone_plain(entry.get("quota_context"))
        if quota_ctx is not None:
            if type(quota_ctx.get("now")) is not int:
                raise ValueError(f"Scenario {entry.get('name')!r} requires an explicit integer clock 'now'")
            label = (stop.reason or "").removesuffix(": quota")
            state, _ = independent_quota(
                quota_ctx["providers"], quota_ctx["latest"], quota_ctx.get("spent") or {},
                quota_ctx["now"], label,
            )
            if options.get("quota_state", state) != state:
                raise ValueError(f"Scenario {entry.get('name')!r} has a quota_state that contradicts quota_context")
            options["quota_state"] = state
        if stale_batch and not stop.active_run and not stop.unknown_outcome and not stop.drift:
            decision = Continuation("owner_required", stop_code(stop), advised_step(stop), None,
                                    "stale_refused_batch_requires_owner")
        else:
            decision = continuation_decision(stop, **options)
        results.append({
            "name": entry["name"],
            "category": decision.category,
            "stop_code": decision.stop_code,
            "advised_step": decision.advised_step,
            "action": decision.action,
            "condition": decision.condition,
            "failure_origin": stop.failure_origin,
            "unknown_outcome": stop.unknown_outcome,
            "quota_state": options.get("quota_state"),
        })
    return results
