"""A local, human-readable receipt. Never an input to approval, delivery or replay."""
import sys
from textwrap import wrap

from . import changed_tests, commit, criteria
from .kernel.errors import VerrunError
from .log_safety import printable, redact_saved
from .policy import receipt
from .policy.candidate import candidate_digest, deleted_files


def literal(value):
    """Keep a value on one line and inert even when the repository uses Markdown in filenames."""
    text = printable(redact_saved(value))
    fence = "`"
    while fence in text:
        fence += "`"
    return f"{fence} {text} {fence}" if "`" in text else f"`{text}`"


def excerpt(data, read_artifact):
    """Use only the approved review. Its prose is a quote, never executable Markdown."""
    info = data["final_review"].get("artifact")
    if not info or info.get("sha256") != data["approvals"]["final"]["binding"].get("final_review"):
        return []
    try:
        review = redact_saved(read_artifact(info)).strip()
    except (OSError, VerrunError, UnicodeError):
        return []
    if not review:
        return []
    text = review if len(review) <= 1200 else review[:1199] + "…"
    return ["", "## From the final review", "",
            f"A model wrote this. {criteria.UNLINKED}", ""] + [
        "    " + row for line in text.splitlines() for row in wrap(printable(line), width=92)
    ]


def render(data, read_artifact, changed=()):
    """Summarise one approved candidate using only saved evidence, including on a later commit."""
    if data.get("stage") != "COMPLETED":
        return None
    digest = candidate_digest(data)
    evidence = commit.candidate_evidence(data, digest)
    if evidence["final_approval"] != "recorded" or data.get("verified_candidate") != digest:
        return None
    key = data["task_id"]
    title = (data.get("refinement") or {}).get("title") or "Approved change"
    lines = [f"# {literal(key)} · {literal(title)}", "", f"Approved candidate `{digest[:12]}`"]
    if sha := (data.get("engine_commit") or {}).get("sha"):
        lines.extend(["", f"Local commit {literal(sha)} on {literal(commit.branch(key))}."])
    else:
        lines.extend(["", "Approved patch in `candidate.diff`. No local commit recorded."])
    lines.extend(["", f"Inspect the change with {literal('verrun diff ' + key)}.", "", "## Changed files", ""])
    removed = deleted_files(data)
    manifest = data["baseline"]["manifest"]
    for name in commit.differing(data["edits"], manifest, removed):
        new = manifest.get(name, {}).get("kind", "M") == "M"
        action = "Deleted" if name in removed else "Added" if new else "Updated"
        lines.append(f"- {action} {literal(name)}")
    lines.extend(["", "## Verification", ""])
    if evidence["green"] == "recorded":
        count = evidence["tests"]
        lines.append(f"- GREEN passed · {count} tests" if count else "- GREEN passed · test count unavailable")
        if evidence.get("skipped"):
            lines.append(f"- {evidence['skipped']} skipped tests excluded from the passing count")
    else:
        lines.append("- No matching GREEN records available")
    for item in changed:
        lines.append(f"- {literal(item['test'])} failed in an earlier GREEN. {changed_tests.what_changed(item)}.")
    if data["approvals"]["final"].get("exception") == "external_evidence":
        lines.append("- Code review UNVERIFIED. The terminal owner accepted missing external evidence.")
    if evidence["final_review"] == "APPROVED":
        lines.append("- Final review approved")
        lines.extend(excerpt(data, read_artifact))
    elif evidence["final_review"] == "SKIPPED":
        lines.append("- Model final review skipped. The owner approved the candidate.")
    if label := commit.strictness_receipt(data, read_artifact=read_artifact):
        lines.extend(["", *receipt.lines(label)])
    if engine := receipt.engine_lines(data["approvals"]):
        lines.extend(["", *engine])
    return "\n".join(lines) + "\n"


def save(flow):
    """The approval or commit already succeeded. A missing receipt must never prompt a retry."""
    try:
        if text := render(flow.data, flow.read_artifact, changed_tests.of(flow)):
            flow.artifact("SUMMARY.md", text)
    except (VerrunError, OSError, ValueError, KeyError, TypeError, AttributeError):
        print("[VERRUN] Could not update SUMMARY.md. Approval and delivery are unchanged.", file=sys.stderr)
