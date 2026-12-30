"""Explicit state transitions that separate preserved history from active workflow authority.

This module uses the standard library only and is part of the guarded enforcement closure
via rules.py and reverify.py.
"""

# Keys removed when a changed specification, source or policy requires a fresh refinement.
REFINEMENT_TASK_KEYS = (
    "test_files", "implementation_files", "verification", "production_changed", "consumer_required",
    "red_marker", "red_suite", "red_selector_kind", "red", "test_updates",
)

# Older engines left these behind in BACKLOG until the next scope approval.
PRIOR_REVIEW_KEYS = ("pending_implementation", "blocking_review", "review_snapshot", "finding_registry", "writer_reports")

# Active planning, review, candidate and budget keys cleared on return to BACKLOG.
# auto_recheck records the task's one automatic rebuild across both refinement and baseline changes.
REFINEMENT_DATA_KEYS = (
    "baseline", "agents", "task_hash", "policy_hash", "refinement", "plan", "plan_files", "plan_scope_repair",
    "plan_review_round", "rereview_earlier", "consolidation_from", "final_review",
    "security_final_review", "verified_candidate", "exported_diff", "resume_stage",
    "correction_reason", "review_round", "red_feedback", "red_corrections", "green_correction",
    "dropped_tests", "failures_seen", "red_tests", "set_aside", "learning_candidates",
    "correction_history", "before_updates", "updates_made", "red_test_text", "derived",
    "pending_scope", "scope_extensions", "role_providers", *PRIOR_REVIEW_KEYS,
    "test_failures", "refused_batch", "destructive_migration_approval", "model_calls",
    "prior_model_runs", "extra_calls_by", "clarified_unfinished",
)

# Keys cleared when the owner approves a new source baseline while keeping the current refinement.
NEW_BASELINE_DATA_KEYS = (
    "plan", "plan_files", "plan_scope_repair", "plan_review_round", "rereview_earlier", "consolidation_from",
    "final_review", "security_final_review", "verified_candidate", "exported_diff",
    "resume_stage", "role_providers", "correction_reason", "review_round", "red_feedback",
    "red_corrections", "green_correction", "dropped_tests", "failures_seen", "red_tests",
    "set_aside", "learning_candidates", "correction_history", "before_updates", "updates_made",
    "red_test_text", "derived", *PRIOR_REVIEW_KEYS, "test_failures", "refused_batch",
    "destructive_migration_approval", "pending_scope",
)

# Keys cleared when reverify builds a fresh GREEN + final-review attempt for a supplied commit.
REVERIFY_DATA_KEYS = (
    "verified_candidate", "exported_diff", "final_review", "security_final_review",
    "resume_stage", "correction_reason", "green_correction", "auto_recheck",
    "correction_history", "blocking_review", "review_snapshot", "refused_batch",
)


def reset_for_refinement(task, data):
    """Clear all prior scope, plan, review, candidate and budget authority; keep audit history."""
    for key in REFINEMENT_TASK_KEYS:
        task.pop(key, None)
    for key in REFINEMENT_DATA_KEYS:
        data.pop(key, None)
    data.update(stale=False, reviews={}, approvals={}, edits={}, gates=[], corrections=0,
                plan_revisions=0)


def reset_for_new_baseline(data):
    """Clear prior plan, review, candidate and correction state; keep refinement and audit history."""
    for key in NEW_BASELINE_DATA_KEYS:
        data.pop(key, None)
    data.update(stale=False, reviews={}, approvals={}, edits={}, gates=[], corrections=0,
                plan_revisions=0, stage="REFINED")


def reset_for_reverify(fresh):
    """Clear prior candidate and final-review state; keep approved plan phase and audit history."""
    for key in REVERIFY_DATA_KEYS:
        fresh.pop(key, None)
    registry = fresh.get("finding_registry")
    if isinstance(registry, dict):
        registry.pop("final", None)
        if not registry:
            fresh.pop("finding_registry", None)
    fresh.get("approvals", {}).pop("final", None)
