"""Pure quota-expiry and stop-reason helpers with zero internal dependencies.

Extracted from `metrics.py` so `task_views.stop_decisions` can classify stops without importing
reporting, suggestion or workflow modules. `metrics.py` re-exports every name here verbatim.
"""

# Both the startup call ceiling and the retry decision must use the same hard cap.
MAX_AUTO_CONTINUATIONS = 3

# Only older engines used this diagnostic for a new test in the candidate.
LEGACY_TEST_UPDATE = "scope_request update_existing_test requires an existing file: "
NEW_TEST_QUESTION = "The developer questioned a new test in the candidate: "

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
# Text fallbacks for newer stable stop codes when reading older state.json events without an explicit "code" field.
CODE_FALLBACK_STOPS = (
    ("configuration_required", ("CONFIGURATION_REQUIRED:",)),
    ("missing_evidence", ("MISSING_EVIDENCE:", "GREEN did not run and pass every test that failed in RED")),
    ("environment_failure", ("ENVIRONMENT_FAILURE:", "A required Java runtime is unavailable",
                             "Build environment or dependency resolution is blocked",
                             "RED could not run: build environment or dependency resolution is blocked",
                             "Characterisation checks need every configured build runtime")),
    ("invalid_model_answer", ("Deliverable fields or task/input hashes differ",
                              "Invalid agent verdict for this assignment",
                              "Missing agent report",
                              "Agent returned invalid report payload",
                              "Provider returned a different model from the requested identifier")),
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
    code = event.get("code")
    if isinstance(code, str) and code:
        return code
    note = event.get("note")
    if not isinstance(note, str) or not note.strip():
        return "not_recorded"
    for prefix, reason in (
        ("Correction limit reached", "correction_limit"),
        ("RED assertion was not demonstrated after", "red_limit"),
        ("GREEN test proposal rejected after", "red_limit"),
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
    for reason, openings in (*STATIC_STOPS, *CODE_FALLBACK_STOPS):
        if note.startswith(openings):
            return reason
    if BASELINE_FAILED in note.split("\n", 1)[0]:
        return "baseline_failed"
    return "other"
