"""Shared eligibility for a test writer observation, from the saved task alone."""
from ..policy.candidate import candidate_digest


def feedback_status(data):
    """Return 'available' or 'used' for a stopped new GREEN test, otherwise None."""
    if data.get("stage") != "BLOCKED" or data.get("resume_stage") != "TEST_IMPLEMENTATION":
        return None
    detail = data.get("refinement") or {}
    edits = data.get("edits") or {}
    baseline = data.get("baseline") or {}
    manifest = baseline.get("manifest")
    if (detail.get("verification") != "green" or detail.get("test_updates")
            or data.get("pending_scope") or data.get("stale") or data.get("corrections")
            or not data.get("red_feedback") or "set_aside" in data or not edits
            or not baseline.get("fingerprint") or not isinstance(manifest, dict)):
        return None
    tests = detail.get("test_files") or ()
    if any(name not in tests or (manifest.get(name) or {}).get("kind", "M") != "M" for name in edits):
        return None
    if any(gate.get("gate") != "TESTS-BEFORE-IMPLEMENTATION" for gate in data.get("gates", ())):
        return None
    digest = candidate_digest(data)
    return "used" if any(run.get("test_feedback_for") == digest for run in data.get("runs", ())) else "available"
