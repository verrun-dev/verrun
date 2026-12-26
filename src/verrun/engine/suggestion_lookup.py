"""Pure formatting and reuse-reason helpers for saved suggestions (outside policy_hash)."""
from ..suggestion_records import REUSE_REASONS

DEFAULT_LEAD_LIMIT = 4000
SAFE_STEP_LABELS = {
    "reproduction": "Reproduction proposed",
    "safety_check": "Safety check proposed",
}


def format_suggestion_leads(item, *, max_chars=DEFAULT_LEAD_LIMIT, labels=None):
    """Format a controller-checked suggestion as untrusted leads for the refiner."""
    step_labels = SAFE_STEP_LABELS if labels is None else labels
    lines = [
        "The owner started this task from a recorded suggestion. The controller found each quote below in "
        "the current source. They are leads, not a specification: confirm them, look for callers, tests and "
        "contracts the suggestion missed, and decide the scope and the risk yourself.",
        "Evidence:",
        *(f"- {entry}" for entry in item["evidence"]),
        "Files the suggestion expected to change (not approved):",
        *(f"- {name}" for name in item["files"]),
        "Verification it proposed: " + item["verification"],
        *(f"{label}: {item[key]}" for key, label in step_labels.items() if item.get(key)),
    ]
    return "\n".join(lines)[:max_chars]


def reuse_reason_text(reason):
    """Return the human-readable reason a saved suggestion was not reused."""
    return REUSE_REASONS.get(reason, "the reason is not known to this version")


__all__ = ["DEFAULT_LEAD_LIMIT", "REUSE_REASONS", "SAFE_STEP_LABELS", "format_suggestion_leads", "reuse_reason_text"]
