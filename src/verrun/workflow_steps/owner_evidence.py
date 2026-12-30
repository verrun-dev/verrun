"""Terminal-only acceptance of missing external evidence. Never a model approval."""
import re

from .. import commit
from ..core import json_sha, now, require
from ..green_approval import require_approved_green
from ..log_safety import printable, redact_history
from ..policy.candidate import OWNER
from ..providers import redact

NOTE = "Code review remains UNVERIFIED. The terminal owner accepted the external evidence gap."


def eligible(data):
    """Offer a decision only for the last code review, never a security or change request."""
    review = data.get("final_review") or {}
    event = (data.get("events") or [{}])[-1]
    digest = data.get("verified_candidate")
    security = data.get("security_final_review")
    if not (data.get("stage") == "BLOCKED" and data.get("resume_stage") == "FINAL_REVIEW"
            and event.get("code") == "review_evidence" and event.get("from") == "FINAL_REVIEW"
            and not data.get("stale") and not data.get("pending_scope") and not data.get("blocking_review")
            and digest and review.get("verdict") == "UNVERIFIED" and not review.get("changes")
            and not review.get("test_changes") and not review.get("open_finding_ids")
            and not review.get("blocking_ids") and not review.get("previous_findings")
            and not any(r.get("progress_tests") for r in data.get("correction_history", ()))
            and (review.get("binding") or {}).get("diff_hash") == digest
            and (security is None or security.get("verdict") == "APPROVED")):
        return False
    # Older reviews have no structured distinction between missing checks and
    # defects. Refuse ambiguous blockers, even when there is an evidence gap too.
    for item in review.get("findings", []):
        if item.get("security") or item.get("severity") not in {"note", "blocking"}:
            return False
        if item["severity"] == "blocking" and not re.search(
                r"\b(evidence|probes?|javap|linkage|unproven|verification results?|unverified)\b",
                item.get("text", ""), re.I):
            return False
    # Model text cannot authorize a decision. Require the original matching result,
    # no outstanding requests for edits, and an explicit human judgement of the gap.
    run = next((r for r in reversed(data.get("runs", [])) if r.get("stage") == "final-review"), {})
    if not (run.get("role") == "code_reviewer" and run.get("verdict") == "UNVERIFIED"
            and run.get("artifact") and run["artifact"] == review.get("artifact")
            and run.get("binding") == {**review["binding"], "stage": "final-review"}
            and run.get("findings", []) == review.get("findings", [])):
        return False
    records = commit.green_records(data, digest)
    return bool(records and all(not any(r.get(k) for k in ("missing", "failures", "errors", "skipped"))
                                for r in records) and any(r.get("tests", 0) for r in records))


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
    require(not commit.available(flow), "The candidate already has a commit", code="review_evidence")
    return binding, report


def accept(flow, *, terminal, ask):
    require(terminal, "Only the owner at a terminal can accept missing external evidence", code="review_evidence")
    binding, report = checked(flow)
    key = flow.task["id"]
    branch = commit.branch(key)
    summary = redact(" ".join(redact_history(printable(report, keep="\n\t")).splitlines()))[:1800]
    findings = [redact(" ".join(redact_history(printable(i["text"], keep="\n\t")).splitlines()))[:800]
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
    if ask(question).strip() != f"approve {key}":
        return False
    current, _ = checked(flow)
    require(before == json_sha(current), "Candidate or evidence changed during confirmation", code="review_evidence")
    # Preserve both original verdicts. Save the decision and its transitions together.
    data = flow.data
    at = now()
    data["approvals"]["final"] = {"binding": current, "actor": OWNER, "at": at,
                                 "exception": "external_evidence", "review_verdict": "UNVERIFIED"}
    for target, note in [("FINAL_REVIEW", "Owner inspected the existing review without a model call"),
                         ("FINAL_APPROVAL_REQUIRED", NOTE), ("COMPLETED", "Owner approved the verified candidate")]:
        data["events"].append({"from": data["stage"], "to": target, "at": at, "note": note})
        data["stage"] = target
    data.pop("resume_stage", None)
    flow.state.save()
    return True


def commit_note(flow, planned):
    """Never claim that the model approved a commit with an owner exception."""
    final = flow.data["approvals"]["final"]
    if (flow.data.get("final_review") or {}).get("verdict") == "UNVERIFIED":
        require(final.get("exception") == "external_evidence", "Missing owner exception", code="review_evidence")
        require(final.get("actor") == OWNER and flow.data["final_review"]["verdict"] == "UNVERIFIED"
                and flow.has_approval("final"), "Owner decision is stale", code="review_evidence")
        subject = planned["message"].splitlines()[0]
        planned["message"] = "\n".join([subject, "", NOTE, "", f"Verrun-Task: {flow.task['id']}",
                                        commit.trailer(flow.candidate_hash()), ""])
