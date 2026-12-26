"""Pure decision rules for repeating a build check on the unchanged candidate without a model call.

All functions operate strictly on explicit plain values (`str`, `int`, `bool`, `dict`, `tuple`).
This module imports no `Workflow`, filesystem, clock, model provider, state writer, or CLI module,
and computes no candidate hash itself: callers check stage and marker eligibility first and only
compute `candidate_hash` when a marker in `IMPLEMENTATION` or a pending/passed recheck record
actually requires hash comparison.
"""
from dataclasses import dataclass

INTERRUPTED_STAGES = frozenset({"PAUSED", "BLOCKED", "FAILED"})

OWNER_RECHECK_NOTE = (
    "Owner asked for the build checks again without a model call; the correction is given back"
)
AUTO_RECHECK_PROGRESS = (
    "[VERRUN] correct · proposed no file changes after failed build checks: building the same "
    "candidate again once, without a model call"
)
AUTO_RECHECK_NOTE = (
    "Automatic run: the correction proposed no file changes after failed build checks; the same "
    "candidate is built again once without a model call; the correction is given back"
)
ROLLBACK_CLEARED_KEYS = ("correction_reason", "test_failures", "green_correction")


@dataclass(frozen=True)
class RollbackDecision:
    new_corrections: int
    pop_history: bool
    pop_failure_seen: bool
    clear_keys: tuple[str, ...] = ROLLBACK_CLEARED_KEYS


def marker_candidate(marker: object) -> str | None:
    """Return the non-empty candidate digest from a marker dict, or None for missing/legacy values."""
    if not isinstance(marker, dict):
        return None
    candidate = marker.get("candidate")
    return candidate if isinstance(candidate, str) and candidate else None


def effective_stage(stage: object, resume_stage: object = None) -> str | None:
    """Return the active or resumed workflow stage name."""
    chosen = resume_stage if stage in INTERRUPTED_STAGES else stage
    return chosen if isinstance(chosen, str) else None


def stage_refusal(
    task_id: str,
    *,
    stage: object,
    resume_stage: object = None,
    marker: object = None,
) -> str | None:
    """Check stage and marker eligibility before any candidate hash is computed."""
    if effective_stage(stage, resume_stage) != "IMPLEMENTATION" or marker_candidate(marker) is None:
        return (
            "--recheck only applies to a task that waits for a correction after failed build checks. "
            f"{task_id} is not waiting for one."
        )
    return None


def candidate_refusal(marker: object, candidate_hash: object) -> str | None:
    """Compare the marker's recorded candidate digest with the actual candidate digest."""
    expected = marker_candidate(marker)
    if expected is None or not isinstance(candidate_hash, str) or expected != candidate_hash:
        return "--recheck builds the candidate the failed checks saw, and the candidate has changed since."
    return None


def refusal(
    task_id: str,
    *,
    stage: object,
    resume_stage: object = None,
    marker: object = None,
    candidate_hash: object = None,
) -> str | None:
    """Full explicit-value `--recheck` refusal reason, or None when allowed."""
    if reason := stage_refusal(task_id, stage=stage, resume_stage=resume_stage, marker=marker):
        return reason
    return candidate_refusal(marker, candidate_hash)


def can_auto_recheck(
    *,
    auto: bool,
    marker: object,
    has_test_failures: bool,
    has_prior_auto_recheck: bool,
) -> bool:
    """Pre-hash eligibility check for the one-time automatic build recheck after an empty correction."""
    return bool(
        auto
        and marker_candidate(marker) is not None
        and not has_test_failures
        and not has_prior_auto_recheck
    )


def plan_rollback(
    *,
    corrections: object,
    history_last_round: object,
    failures_seen_count: int,
) -> RollbackDecision:
    """Compute the exact state rollback when giving back a build-failure correction round."""
    active = corrections if type(corrections) is int and corrections > 0 else 0
    return RollbackDecision(
        new_corrections=max(0, active - 1),
        pop_history=bool(active > 0 and type(history_last_round) is int and history_last_round == active),
        pop_failure_seen=bool(type(failures_seen_count) is int and failures_seen_count > 0),
        clear_keys=ROLLBACK_CLEARED_KEYS,
    )


def pending_record(marker: dict, artifact_path: str) -> dict:
    """Construct the saved `auto_recheck` marker before running the single automatic rebuild."""
    candidate = marker_candidate(marker)
    if candidate is None:
        raise ValueError("Cannot create pending auto_recheck record without a valid candidate digest")
    return {
        "candidate": candidate,
        "gate": marker.get("gate"),
        "first_failure": marker.get("first_failure"),
        "artifact": artifact_path,
        "outcome": "pending",
    }


def has_pending_candidate(auto_recheck: object) -> str | None:
    """Return the candidate digest of an in-flight automatic rebuild, or None when not pending."""
    if not isinstance(auto_recheck, dict) or auto_recheck.get("outcome") != "pending":
        return None
    return marker_candidate(auto_recheck)


def is_pending_for(auto_recheck: object, candidate_hash: object) -> bool:
    """True iff `auto_recheck` is pending for this exact candidate digest."""
    expected = has_pending_candidate(auto_recheck)
    return bool(expected is not None and isinstance(candidate_hash, str) and expected == candidate_hash)


def settle_interrupted(
    *,
    stage: object,
    resume_stage: object = None,
    auto_recheck: object = None,
    green_correction: object = None,
) -> dict | None:
    """The marker to restore when an automatic rebuild was left pending at IMPLEMENTATION, else None.

    A pending rebuild belongs at GREEN_VERIFICATION, where a resume builds it again. At IMPLEMENTATION without
    a marker it can only mean that the process ended after the correction was saved and before the rebuild was
    marked failed. The caller marks it failed and keeps the returned marker only for the same candidate.
    """
    candidate = has_pending_candidate(auto_recheck)
    if (candidate is None or effective_stage(stage, resume_stage) != "IMPLEMENTATION"
            or marker_candidate(green_correction) is not None):
        return None
    return {"candidate": candidate, "gate": auto_recheck.get("gate"),
            "first_failure": auto_recheck.get("first_failure")}


def passed_note_text(*, gate: object, first_failure: object) -> str:
    """Raw wording for a passed automatic rebuild before credential redaction and length bounding."""
    gate_label = gate if isinstance(gate, str) and gate else "a check"
    detail = f"first failure {first_failure}" if isinstance(first_failure, str) and first_failure else (
        "no failing test was reported"
    )
    return f"First build failed: {gate_label}, {detail}; the unchanged candidate passed when built again."


def passed_note_candidate(auto_recheck: object) -> str | None:
    """Return the candidate digest of a passed automatic rebuild with a non-empty note, else None."""
    if not isinstance(auto_recheck, dict) or auto_recheck.get("outcome") != "passed":
        return None
    note = auto_recheck.get("note")
    if not isinstance(note, str) or not note:
        return None
    return marker_candidate(auto_recheck)


def passed_note_for(
    auto_recheck: object,
    *,
    candidate_hash: object = None,
    has_live_candidate: bool = False,
    verified_candidate: object = None,
) -> str | None:
    """Return the passed automatic rebuild note iff it belongs to the active candidate in hand."""
    target = passed_note_candidate(auto_recheck)
    if target is None:
        return None
    active = candidate_hash if has_live_candidate else verified_candidate
    return auto_recheck["note"] if isinstance(active, str) and active == target else None


def empty_correction_stop_message(
    path: str,
    *,
    stage: str = "correct",
    has_green_correction: bool = False,
) -> str:
    """Standard stop message when a writer proposed no file changes."""
    suffix = (
        ", or --recheck to build the same candidate again without a model call."
        if stage == "correct" and has_green_correction
        else "."
    )
    return (
        f"The writer proposed no file changes; its reasons are in {path}. "
        f"A resume replays this saved answer: add --retry-agent to ask again{suffix}"
    )
