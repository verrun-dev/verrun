"""Terminal-only acceptance of missing external evidence. Never a model approval."""
from .. import commit
from ..core import Blocked, json_sha, require, sha
from ..green_approval import require_approved_green
from ..log_safety import printable, read_regular, redact_history
from ..policy.candidate import OWNER
from ..providers import redact
from ..review_tracking import registered_gaps
from ..rules import approval_entry

NOTE = commit.EXCEPTION_NOTE
CHANGED = "Candidate or evidence changed during confirmation"


class CheckpointChanged(Blocked):
    """Do not save an in-memory copy over a replaced or unreadable checkpoint."""


def _checkpoint(state):
    try:
        return sha(read_regular(state.file))
    except (Blocked, OSError) as error:
        raise CheckpointChanged(CHANGED, code="review_evidence") from error


def _security_clear(review):
    findings = review.get("findings", [])
    return isinstance(findings, list) and all(
        isinstance(item, dict) and item.get("severity") == "note" and not item.get("security")
        and item.get("kind") in (None, "advisory") and not item.get("edits")
        for item in findings)


def _matches(review, run, binding, role, verdict):
    """Match the original result, including all findings and the reviewed candidate."""
    artifact = review.get("artifact")
    return (isinstance(artifact, dict) and bool(artifact.get("path") and artifact.get("sha256"))
            and run.get("role") == role and run.get("verdict") == review.get("verdict") == verdict
            and run.get("binding") == binding and run.get("artifact") == artifact
            and run.get("findings", []) == review.get("findings", [])
            and not any(item.get(key) for item in (run, review)
                        for key in ("changes", "test_changes", "scope_request", "open_finding_ids", "blocking_ids")))


def _green(data, digest):
    records = commit.green_records(data, digest)
    if not records:
        return False
    # An older passing batch cannot stand in for a later failure or missing report.
    latest = next((item for item in reversed(data.get("gates", ())) if item.get("candidate") == digest
                   and str(item.get("evidence")).startswith("green-evidence-")), None)
    if latest and latest["evidence"] != records[0]["evidence"]:
        return False
    counted = False
    for gate in records:
        if any(gate.get(k) for k in ("missing", "failures", "errors", "skipped", "reason",
                                     "failure_details", "environment_failure")):
            return False
        if str(gate.get("gate")).startswith("DIFF-"):
            continue  # git diff returns 1 on differences and supplies no test evidence
        tests = gate.get("tests", 0)
        if type(gate.get("exit_code")) is not int or gate["exit_code"] != 0 or type(tests) is not int or tests < 0:
            return False
        counted |= tests > 0
    return counted


def eligible(data):
    """Offer a terminal decision only for an isolated, current external evidence gap."""
    review = data.get("final_review") or {}
    event = (data.get("events") or [{}])[-1]
    digest = data.get("verified_candidate")
    security = data.get("security_final_review")
    if not (data.get("stage") == "BLOCKED" and data.get("resume_stage") == "FINAL_REVIEW"
            and event.get("code") == "review_evidence" and event.get("from") == "FINAL_REVIEW"
            and event.get("to", "BLOCKED") == "BLOCKED"
            and not data.get("engine_commit") and "final" not in data.get("approvals", {})
            and not data.get("stale") and not data.get("pending_scope") and not data.get("blocking_review")
            and digest and not review.get("previous_findings")
            and not any(r.get("progress_tests") for r in data.get("correction_history", ()))
            and (review.get("binding") or {}).get("diff_hash") == digest and registered_gaps(data, review)):
        return False
    if any(entry.get("status") == "open" for phase in ("plan", "final")
           for slot in data.get("finding_registry", {}).get(phase, {}).values()
           for entry in slot.get("entries", ())):
        return False
    binding = {**review["binding"], "stage": "final-review"}
    runs = [run for run in data.get("runs", ()) if run.get("stage") == "final-review"]
    if not runs or not _matches(review, runs[-1], binding, "code_reviewer", "UNVERIFIED"):
        return False
    # A later label cannot cancel an earlier adverse review of this candidate.
    same = [r for r in runs if r.get("binding") == binding and r.get("verdict")]
    if any(r.get("verdict") != "APPROVED" for r in same[:-1]):
        return False
    prior = next((r for r in reversed(same) if r.get("role") == "security_reviewer"), None)
    if (not security or not prior or security.get("binding") != binding
            or security.get("artifact") == review["artifact"] or not _security_clear(security)
            or not _matches(security, prior, binding, "security_reviewer", "APPROVED")):
        return False
    return _green(data, digest)


def checked(flow):
    """Repeat every identity and build check on both sides of the terminal question."""
    flow.prepare(write=False)
    data = flow.data
    require(eligible(data), "No current code review awaiting external evidence", code="review_evidence")
    require(flow.has_approval("baseline") and (not flow.planned() or flow.has_approval("plan")),
            "The approved source or plan has changed", code="review_evidence")
    review = data["final_review"]
    require(review["binding"] == flow.binding(diff=True) and data["verified_candidate"] == flow.candidate_hash(),
            "The code review is for a different candidate", code="review_evidence")
    require(flow.read_artifact(data["exported_diff"]) == flow.diff_text(),
            "Exported candidate diff is stale", code="review_evidence")
    report = flow.read_artifact(review["artifact"])
    require(report.strip(), "Missing code review report", code="review_evidence")
    flow.require_approved_test_lines()
    flow.require_red_tests()
    require_approved_green(flow)
    flow.quality_summary()
    require(flow.security_review() == bool(data.get("security_final_review")),
            "The independent security review must approve first", code="review_evidence")
    binding = flow.approval_value("final")  # checks security, plan, findings and their original artifacts
    require(not binding.get("final_review_skipped"), "A skipped review cannot be accepted as evidence",
            code="review_evidence")
    require(not commit.available(flow), "The candidate already has a commit", code="review_evidence")
    return binding, report


def accept(flow, *, terminal, ask):
    require(terminal, "Only the owner at a terminal can accept missing external evidence", code="review_evidence")
    saved = _checkpoint(flow.state)
    binding, report = checked(flow)
    key = flow.task["id"]
    branch = commit.branch(key)
    summary = redact(" ".join(redact_history(printable(report, keep="\n\t")).splitlines()))[:1800]
    findings = [f"{i['criterion_id']} ({i['evidence_requirement_id']}) {i['text']}"
                for i in flow.data["final_review"].get("findings", []) if i.get("severity") == "blocking"]
    question = "\n".join([
        f"{key} · GREEN passed · candidate {binding['diff_hash'][:12]}",
        "Code review UNVERIFIED. Read the review and diff before deciding.",
        f"Review file: {printable(flow.data['final_review']['artifact']['path'])}",
        "Reviewer text (untrusted):", summary, *findings, "",
        "Only proceed if the sole gap is external evidence and you have verified there is no code defect.",
        f"Accept that gap and create one local commit on {branch}? No model call, merge or push.",
        f"Type approve {key} to record your exception. Enter declines: "])
    before = json_sha(binding)
    try:
        if ask(question).strip() != f"approve {key}":
            return False
        current, _ = checked(flow)
        require(before == json_sha(current), CHANGED, code="review_evidence")
    finally:
        # The cooperative task lock cannot prevent a separate editor replacing state.json.
        if _checkpoint(flow.state) != saved:
            raise CheckpointChanged(CHANGED, code="review_evidence")
    # Preserve both original verdicts. Save the decision and its transitions together.
    data = flow.data
    approval = approval_entry(current, OWNER)
    at = approval["at"]
    data["approvals"]["final"] = {**approval, "exception": "external_evidence", "review_verdict": "UNVERIFIED"}
    for target, note in [("FINAL_REVIEW", "Owner inspected the existing review without a model call"),
                         ("FINAL_APPROVAL_REQUIRED", NOTE), ("COMPLETED", "Owner approved the verified candidate")]:
        data["events"].append({"from": data["stage"], "to": target, "at": at, "note": note})
        data["stage"] = target
    data.pop("resume_stage", None)
    flow.state.save()
    return True


def commit_note(flow, planned):
    """Check the exception without rewriting the commit's evidence or attribution."""
    final = flow.data["approvals"]["final"]
    unverified = (flow.data.get("final_review") or {}).get("verdict") == "UNVERIFIED"
    if unverified or final.get("exception") == "external_evidence":
        require(unverified and final.get("exception") == "external_evidence"
                and final.get("actor") == OWNER and final.get("review_verdict") == "UNVERIFIED"
                and flow.has_approval("final"), "Owner decision is stale", code="review_evidence")
        require(NOTE in planned["message"].splitlines()[1:],
                "Commit message is missing the owner exception", code="review_evidence")
