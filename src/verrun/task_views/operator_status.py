"""Pure closed-vocabulary operator status shared by CLI `status --json` and `ReadOnlyController`.

This module imports zero internal `verrun` modules so importing `verrun.task_views.operator_status`
in a fresh process loads only three modules and introduces zero import cycles.

Every field uses a closed vocabulary or non-negative integer / null count. No commands, project
names, filesystem paths, raw event notes, model/provider identities, or candidate hashes ever enter
or leave this module. Clients pair their own local project identifier with `id`.
"""
from dataclasses import dataclass
import re

SCHEMA_VERSION = 1

TASK_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")

KNOWN_STAGES = frozenset({
    "BACKLOG",
    "REFINING",
    "REFINED",
    "PLANNING",
    "PLAN_READY",
    "PLAN_REVIEW",
    "CHANGES_REQUIRED",
    "PLAN_APPROVAL_REQUIRED",
    "TEST_IMPLEMENTATION",
    "RED_VERIFICATION",
    "IMPLEMENTATION",
    "GREEN_VERIFICATION",
    "FINAL_REVIEW",
    "FINAL_APPROVAL_REQUIRED",
    "COMPLETED",
    "BLOCKED",
    "FAILED",
    "PAUSED",
    "CANCELLED",
})
STAGES = KNOWN_STAGES | {"unknown"}

ACTIVITIES = frozenset({
    "working",
    "waiting_for_approval",
    "paused",
    "blocked",
    "failed",
    "completed",
    "cancelled",
    "idle",
    "unknown",
})

REASON_CODES = frozenset({
    "active_run",
    "completed",
    "cancelled",
    "unavailable",
    "unknown_outcome",
    "baseline_changed",
    "scope_extension",
    "call_limit",
    "extra_calls",
    "approval",
    "correction_limit",
    "plan_limit",
    "quota",
    "replayed_answer",
    "refinement_incomplete",
    "attention",
    "blocked",
    "failed",
    "paused",
    "ready",
})

RESPONSIBLES = frozenset({"engine", "owner", "operator", "none", "unknown"})
BASELINE_ACTIONS = frozenset({"approve_baseline", "refine", "inspect", None})
INTERRUPTED_STAGES = frozenset({"PAUSED", "BLOCKED", "FAILED"})

# Fixed, safe ASCII status phrases (max 16 chars) for 38-column operator displays.
COMPACT_LABELS = {
    "active_run": "running",
    "completed": "completed",
    "cancelled": "cancelled",
    "unavailable": "status unknown",
    "unknown_outcome": "confirm resume",
    "scope_extension": "owner scope",
    "call_limit": "owner call limit",
    "extra_calls": "owner more calls",
    "approval": "owner approval",
    "correction_limit": "correction limit",
    "plan_limit": "plan limit",
    "quota": "provider quota",
    "replayed_answer": "saved answer",
    "refinement_incomplete": "clarify spec",
    "attention": "inspect task",
    "blocked": "blocked",
    "failed": "failed",
    "paused": "paused",
    "ready": "ready",
}
COMPACT_BASELINE_LABELS = {
    "approve_baseline": "owner baseline",
    "refine": "refine baseline",
    "inspect": "inspect baseline",
}


@dataclass(frozen=True)
class OperatorFacts:
    task_id: object
    stage: object = "unknown"
    activity: object = "unknown"
    stop_code: object = None
    next_round_reason: object = None
    needs_approval: object = None
    has_baseline_approval: bool = False
    refinement_outcome: object = None
    baseline_action: object = None
    model_calls: object = None
    unknown_outcome: bool = False
    quota_stop: bool = False
    replayed_answer: bool = False
    extra_calls_waiting: bool = False
    available: bool = True


def _clean_task_id(task_id: object) -> str | None:
    if isinstance(task_id, str) and TASK_ID_RE.fullmatch(task_id):
        return task_id
    return None


def _clean_calls(value: object) -> int | None:
    if type(value) is int and value >= 0:
        return value
    return None


def unavailable_operator_status(task_id: object) -> dict:
    """Closed-vocabulary status when task state cannot be read or validated."""
    return {
        "schema_version": SCHEMA_VERSION,
        "id": _clean_task_id(task_id),
        "stage": "unknown",
        "activity": "unknown",
        "reason_code": "unavailable",
        "responsible": "unknown",
        "baseline_action": None,
        "model_calls": None,
    }


def _passive_activity(stage: str) -> str:
    return stage.lower() if stage in INTERRUPTED_STAGES else "idle"


def derive_operator_status(facts: OperatorFacts) -> dict:
    """Derive one unambiguous, closed-list operator status from normalized task facts."""
    clean_id = _clean_task_id(facts.task_id)
    if (
        not facts.available
        or clean_id is None
        or not isinstance(facts.stage, str)
        or facts.stage not in KNOWN_STAGES
        or not isinstance(facts.activity, str)
        or facts.activity not in (ACTIVITIES - {"unknown"})
    ):
        return unavailable_operator_status(clean_id)

    stage = facts.stage
    calls = _clean_calls(facts.model_calls)

    def _pack(activity: str, reason_code: str, responsible: str, baseline_action: str | None = None) -> dict:
        assert stage in STAGES
        assert activity in ACTIVITIES
        assert reason_code in REASON_CODES
        assert responsible in RESPONSIBLES
        assert baseline_action in BASELINE_ACTIONS
        return {
            "schema_version": SCHEMA_VERSION,
            "id": clean_id,
            "stage": stage,
            "activity": activity,
            "reason_code": reason_code,
            "responsible": responsible,
            "baseline_action": baseline_action,
            "model_calls": calls,
        }

    # 1. Terminal stages always override stale stop history, drift markers, or timers.
    if stage in {"COMPLETED", "CANCELLED"}:
        done = stage.lower()
        return _pack(done, done, "none")

    # 2. Live execution wins over in-flight unfinished call markers and working-tree drift.
    if facts.activity == "working" or facts.next_round_reason == "active_run":
        return _pack("working", "active_run", "engine")

    # 3. M6: interrupted model call with unknown outcome requires human confirmation at a terminal.
    if facts.unknown_outcome or facts.next_round_reason == "unknown_outcome":
        return _pack(_passive_activity(stage), "unknown_outcome", "owner")

    # 4. Baseline drift: `approve_baseline` waits on the owner; `refine` and `inspect` require operator action.
    if facts.stop_code == "baseline_changed":
        action = facts.baseline_action if facts.baseline_action in {"approve_baseline", "refine"} else "inspect"
        if action == "approve_baseline" and facts.refinement_outcome != "ready":
            action = "refine"
        if action == "approve_baseline":
            return _pack("waiting_for_approval", "baseline_changed", "owner", "approve_baseline")
        return _pack(_passive_activity(stage), "baseline_changed", "operator", action)

    # 5. Additional scope requested by a writer waits on the owner.
    if facts.stop_code == "scope_extension":
        return _pack("waiting_for_approval", "scope_extension", "owner")

    # 6. Pre-run attention issue requires operator inspection.
    if facts.stop_code == "attention":
        return _pack(_passive_activity(stage), "attention", "operator")

    # 7. Hard iteration limits stop for reassessment.
    if facts.stop_code in {"correction_limit", "plan_limit"}:
        return _pack("blocked", facts.stop_code, "operator")

    # 8. Model call limit reached (precedes `needs_approval` from `extra_calls_since`).
    if facts.stop_code == "call_limit" or facts.next_round_reason == "call_limit":
        return _pack("paused", "call_limit", "owner")

    # 9. Extra model calls beyond the approved scope wait on the owner.
    if (
        facts.extra_calls_waiting
        or facts.next_round_reason == "extra_calls"
        or facts.needs_approval == "extra model calls"
    ):
        return _pack("waiting_for_approval", "extra_calls", "owner")

    # 10. Stage approval boundary: missing `needs_approval` never grants permission!
    unapproved_ready_scope = (
        stage == "REFINED"
        and facts.refinement_outcome == "ready"
        and not facts.has_baseline_approval
    )
    if (
        facts.stop_code in {"approval", "approval_required"}
        or stage in {"PLAN_APPROVAL_REQUIRED", "FINAL_APPROVAL_REQUIRED"}
        or unapproved_ready_scope
        or bool(facts.needs_approval)
    ):
        return _pack("waiting_for_approval", "approval", "owner")

    # 11. Refinement finished without `ready` outcome (e.g. `needs_clarification` / `duplicate`).
    if stage == "REFINED" and facts.refinement_outcome != "ready" and not facts.has_baseline_approval:
        return _pack("idle", "refinement_incomplete", "operator")

    # 12. Interrupted stages without higher-priority owner gates.
    if stage == "BLOCKED":
        reason = "quota" if facts.quota_stop else "replayed_answer" if facts.replayed_answer else "blocked"
        return _pack("blocked", reason, "operator")
    if stage == "FAILED":
        return _pack("failed", "failed", "operator")
    if stage == "PAUSED":
        return _pack("paused", "paused", "operator")

    # 13. Clean ready checkpoint (`BACKLOG`, approved `REFINED`, or intermediate checkpoint).
    return _pack("idle", "ready", "operator")


def operator_status_from_status(info: object) -> dict:
    """Derive `operator_status` from a `views.status` dictionary (including minimal test mocks)."""
    if not isinstance(info, dict):
        return unavailable_operator_status(None)
    existing = info.get("operator_status")
    if (
        isinstance(existing, dict)
        and existing.get("schema_version") == SCHEMA_VERSION
        and _clean_task_id(existing.get("id")) is not None
        and existing.get("stage") in STAGES
        and existing.get("activity") in ACTIVITIES
        and existing.get("reason_code") in REASON_CODES
        and existing.get("responsible") in RESPONSIBLES
        and existing.get("baseline_action") in BASELINE_ACTIONS
        and (existing.get("model_calls") is None or _clean_calls(existing.get("model_calls")) is not None)
    ):
        return dict(existing)

    timing = info.get("timing")
    raw_activity = timing.get("activity") if isinstance(timing, dict) else None
    stage = info.get("stage")
    if raw_activity is None and isinstance(stage, str) and stage in KNOWN_STAGES:
        if stage in {"COMPLETED", "CANCELLED"}:
            raw_activity = stage.lower()
        elif stage in INTERRUPTED_STAGES:
            raw_activity = stage.lower()
        elif info.get("needs_approval"):
            raw_activity = "waiting_for_approval"
        else:
            raw_activity = "idle"

    next_round = info.get("next_round")
    round_reason = next_round.get("reason") if isinstance(next_round, dict) else None
    changes = info.get("baseline_changes")
    baseline_action = changes.get("action") if isinstance(changes, dict) else None
    scope = info.get("scope")
    refinement_outcome = scope.get("outcome") if isinstance(scope, dict) else "ready"
    approvals = info.get("approvals")
    has_baseline_approval = bool(
        isinstance(approvals, dict) and ("scope" in approvals or "baseline" in approvals)
    )
    mc = info.get("model_calls")
    total_calls = mc.get("total") if isinstance(mc, dict) else mc
    return derive_operator_status(
        OperatorFacts(
            task_id=info.get("id"),
            stage=stage,
            activity=raw_activity,
            stop_code=info.get("stop_code"),
            next_round_reason=round_reason,
            needs_approval=info.get("needs_approval"),
            has_baseline_approval=has_baseline_approval,
            refinement_outcome=refinement_outcome,
            baseline_action=baseline_action,
            model_calls=total_calls,
            unknown_outcome=round_reason == "unknown_outcome",
            extra_calls_waiting=round_reason == "extra_calls" or info.get("needs_approval") == "extra model calls",
            available=True,
        )
    )


def format_compact_line(project_label: str, record: dict, *, width: int = 38) -> str:
    """Format one safe, fixed-text status line within `width` columns (default 38).

    Only closed-list labels and sanitized ASCII tokens are rendered; no untrusted prose is used.
    """
    proj = re.sub(r"[^A-Za-z0-9_-]", "", str(project_label or "proj"))[:7] or "proj"
    task_id = _clean_task_id(record.get("id") if isinstance(record, dict) else None) or "????"
    task_id = task_id[:5]
    reason = record.get("reason_code") if isinstance(record, dict) else "unavailable"
    action = record.get("baseline_action") if isinstance(record, dict) else None
    if reason == "baseline_changed":
        phrase = COMPACT_BASELINE_LABELS.get(action, "inspect baseline")
    else:
        phrase = COMPACT_LABELS.get(reason, "status unknown")
    calls = _clean_calls(record.get("model_calls") if isinstance(record, dict) else None)
    if calls is None:
        calls_text = "--"
    elif calls < 100:
        calls_text = f"{calls}c"
    else:
        calls_text = "99+c"
    # Layout (max 38 chars): `<proj:7> <id:5> <phrase:16> <calls:>6>` -> 7+1+5+1+16+1+6 = 37 <= 38.
    line = f"{proj:<7} {task_id:<5} {phrase:<16} {calls_text:>6}"
    return line[:width]
