"""A local, human-readable receipt. Never an input to approval, delivery or replay."""
import sys
from textwrap import wrap

from . import changed_tests, commit, criteria
from .core import writer_edits
from .kernel import json_sha
from .kernel.errors import VerrunError
from .log_safety import printable, redact_saved
from .markdown_text import literal
from .policy import receipt
from .policy.candidate import candidate_digest, deleted_files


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


def _additions(data, digest):
    """Read a single GREEN batch and its saved checkpoint for these exact edits."""
    from . import checkpoints, green_requirements
    from .verification import skips

    folder = next((r["evidence"] for r in reversed(data["gates"]) if r.get("candidate") == digest
                   and str(r.get("evidence")).startswith("green-evidence-")), None)
    if not folder:
        return {}
    records = [r for r in data["gates"] if r.get("evidence") == folder]
    if not any(checkpoints.current(point, data["policy_hash"]) and point.get("evidence")
               and point.get("baseline_commit") == data["baseline"]["commit"]
               and point.get("records") == records and checkpoints.reusable(point, "green")
               for point in data.get("quality_checkpoints", {}).values()):
        return {}
    reports = [r for r in records if "tests" in r or r.get("reports")]
    if (not all(r.get("candidate") == digest and skips.consistent(r) for r in records)
            or not reports or not all(r.get("skipped") == 0 and skips.passing_group(r) for r in reports)):
        return {}
    return green_requirements.preserved_additions(records)


def _characterisation_passed(data, candidate):
    """Match the tests-only build to the approved change without consulting today's project."""
    try:
        final = data["approvals"]["final"]["binding"]
        scope = final.get("scope", {})
        if (scope.get("verification") != "preserve" or scope.get("test_moves")
                or any(data["approvals"]["baseline"]["binding"][k] != final[k]
                       for k in ("scope", "baseline_commit", "source_fingerprint", "policy_hash", "task_hash"))
                or data["policy_hash"] != final["policy_hash"] or data["task_hash"] != final["task_hash"]):
            return False
        tests = {k: v for k, v in writer_edits(data).items() if k in scope["test_files"]}
        before = json_sha({"baseline": data["baseline"]["fingerprint"], "edits": tests})
        if not tests or before == candidate:
            return False
        original = _additions(data, before)
        changed = _additions(data, candidate)
        return bool(original) and all(changed.get(test, 0) >= n for test, n in original.items())
    except (VerrunError, KeyError, TypeError, AttributeError, ValueError):
        return False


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
        if _characterisation_passed(data, digest):
            lines.append("- PRESERVE · Characterisation tests passed on the original code and on the approved candidate.")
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
