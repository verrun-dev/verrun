"""Read correction history and decide when a review can justify one more round.

The workflow supplies the validated findings and checks the live candidate.
These decisions do not spend calls, grant approval or modify history.
"""
from ..finding_routing import edits_test_writer, scope_of


RESOLVED = "previous_findings_resolved"
VERIFIED = "regressions_verified"


def evidence(data):
    """Findings survive eviction of the full reviews, including older candidate identities."""
    history = data.get("correction_history") or []
    if not history:
        return []
    rounds = history[0].get("earlier_reviews", []) + history
    return [entry for entry in rounds if entry.get("findings")]


def progress_tests(data):
    """The last correction carries the test digests for the extra round."""
    history = data.get("correction_history")
    return history[-1].get("progress_tests") if history else None


def corrections(data):
    """A new baseline or refinement clears history and resets the review count."""
    return data.get("review_corrections", 0) if "correction_history" in data else 0


def requested_field(data, limit, *, has_tests):
    """Only ask about resolution at the limit, with evidence for every review."""
    if progress_tests(data):
        return VERIFIED
    if limit and corrections(data) == limit and has_tests and len(evidence(data)) == limit:
        return RESOLVED
    return None


def fresh_regression(data, task, found, *, updated):
    """One or two distinct actionable findings must require a change to a writable test."""
    current = data.get("verified_candidate")
    earlier = evidence(data)
    if not current or not earlier or not 1 <= len(found) <= 2:
        return False
    if any(not entry.get("candidate") or entry["candidate"] == current for entry in earlier):
        return False
    writable = scope_of(task) - updated
    seen = {text.casefold() for entry in earlier for text in entry["findings"]}
    for finding in found:
        edits = finding.get("edits")
        text = finding["text"].casefold()
        if (finding.get("origin") not in ("introduced", "missed") or not edits
                or not set(edits) <= writable or text in seen):
            return False
        seen.add(text)
    return any(edits_test_writer(task, finding) for finding in found)


def at_limit(data, limit):
    """Return the stored review a person can reconsider, including older saved tasks."""
    if (data["stage"] != "BLOCKED" or data.get("resume_stage") != "FINAL_REVIEW"
            or corrections(data) != limit or progress_tests(data)):
        return None
    saved = data.get("blocking_review")
    if not saved:
        # Earlier versions retained the code review but only approved security reviews.
        events = data.get("events") or []
        if not events or not events[-1]["note"].startswith("Correction limit reached"):
            return None
        saved = {"review": data.get("final_review"), "security": False, "at_limit": True,
                 "candidate": data.get("verified_candidate")}
    item = saved["review"]
    if saved["at_limit"] and item and item["verdict"] == "CHANGES_REQUIRED":
        return saved
    return None
