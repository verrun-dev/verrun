"""Pure quota-expiry and stop-reason helpers with zero internal dependencies.

Extracted from `metrics.py` so `task_views.stop_decisions` can classify stops without importing
reporting, suggestion or workflow modules. `metrics.py` re-exports every name here verbatim.
"""

# The controller's own fixed openings of a stop note, as intake.py, workflow.py and workflow_reviews.py word
# them. Read after every older group, so a note that matched before still gets the same reason.
STATIC_STOPS = (
    ("refinement_format", ("Invalid refinement title:", "Refined specification is missing required sections (")),
    ("refinement_scope", ("A ready specification requires concrete implementation scope",
                          "Test and production scope must be separate", "Scope exceeds the file limit.")),
    ("writer_no_changes", ("The writer proposed no file changes;",
                           "The implementation writer changed nothing and its report names ")),
    ("review_evidence", ("Independent review requires more evidence", "Final review requires more evidence",
                         "Final security review requires more evidence")),
)
# The gate name comes first, so this is looked for in the first line only: later lines quote the build.
BASELINE_FAILED = " also fails without this task's changes: the approved source does not build "


def exhausted(quota, at):
    """The epoch second a reported limit lifts, while it still refuses calls; None when nothing is known to refuse."""
    if not quota or quota.get("status") != "rejected":
        return None
    lifts = quota.get("resets_at")
    return lifts if lifts and lifts > at else None


def stop_reason(event):
    """Group the controller's notes without printing arbitrary diagnostics or model text."""
    note = event.get("note")
    if not isinstance(note, str) or not note.strip():
        return "not_recorded"
    for prefix, reason in (
        ("Correction limit reached", "correction_limit"),
        ("RED assertion was not demonstrated after", "red_limit"),
        ("Plan revision limit reached", "plan_revision_limit"),
        ("Plan revision ", "plan_revision_approval"),
        ("Model call limit reached", "model_call_limit"),
        ("Waiting for your yes to", "extra_calls"),
        (("Interrupted by owner", "Requested from terminal"), "owner"),
        ("Identity drift", "baseline_changed"),
    ):
        if note.startswith(prefix):
            return reason
    if "outside the approved scope" in note or "not among the files" in note:
        return "outside_scope"
    failure = note.rsplit(": ", 1)[-1]
    if failure in ("quota", "timeout", "process_error", "model_unavailable", "authentication", "permission"):
        return failure
    for reason, openings in STATIC_STOPS:
        if note.startswith(openings):
            return reason
    if BASELINE_FAILED in note.split("\n", 1)[0]:
        return "baseline_failed"
    return "other"
