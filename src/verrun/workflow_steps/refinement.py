"""Assemble a refinement request and check the answer against an owner's pinned order."""
import json

from .. import feature_plan, progress, scope_advice
from ..discovery import snapshot_index
from ..intake import CHANGELOG, HEADINGS, REFINEMENT
from ..kernel import require, safe_path, selected, sha
from ..policy import approval_points
from ..workflow_context import READ_ONLY_CONTEXT_HEADING, partition_refine_suggestions


def source_context(root, cfg, manifest, detail):
    """A proposed new writer is not a source file. Leave the original answer and both writer lists intact."""
    if not isinstance(manifest, dict) or not isinstance(detail, dict) or detail.get("outcome") != "ready":
        return detail
    for field in ("paths", "test_files", "implementation_files"):
        values = detail.get(field)
        if not isinstance(values, list) or len(values) > scope_advice.FILE_LIST_LIMIT or not all(
                isinstance(value, str) for value in values):
            return detail  # let the ordinary validator report malformed or oversized lists
    writers = set(detail["test_files"] + detail["implementation_files"])
    new = set()
    for path in detail["paths"]:
        if path not in writers or path in manifest or not selected(cfg, path):
            continue
        try:
            safe_path(root, path).stat()
        except FileNotFoundError:
            new.add(path)
        except (OSError, ValueError):
            continue  # no evidence of absence
    if not new:
        return detail
    return {**detail, "paths": [path for path in detail["paths"] if path not in new]}


def context_for(root, cfg, task, data, suggestions, evidence, fresh, unused, *, hints_for, leads):
    # Discovery offers evidence only. The refiner must justify any write access separately.
    tests, other, read_only = partition_refine_suggestions(cfg, suggestions)
    baseline = data["baseline"]
    context = {}
    if index := snapshot_index(cfg, baseline):
        context["Source files by directory (untrusted, no write approval)"] = index
    manifest = baseline.get("manifest")
    if manifest is not None and (CHANGELOG not in manifest or manifest[CHANGELOG]["kind"] == "M"):
        context["Absent from this snapshot"] = CHANGELOG
    context["Targeted discovery"] = evidence
    if counts := scope_advice.retry_feedback(data.get("runs"), fresh=fresh):
        context["Previous scope refused by the engine"] = counts
    if kind := task.get("kind"):
        context["Registered task kind"] = kind
    if task.get("kind") == "refactor" and cfg["quality"].get("modules"):
        from ..evidence.groups import report_key
        context["Mandatory test report groups for explicit moves"] = json.dumps({
            report_key(check["name"], label): path
            for check in cfg["quality"].get("checks", ()) if "when" not in check
            for label, path in check.get("reports", {}).items()})
    if tests:
        context["Existing tests to inspect (unapproved)"] = "\n".join(tests)
    if other:
        context["Suggested context paths"] = "\n".join(other)
    if read_only:
        context[READ_ONLY_CONTEXT_HEADING] = "\n".join(read_only)
    if hints := hints_for(root, cfg, data["baseline"], suggestions):
        context["Git co-change hints (untrusted paths to inspect, no write approval)"] = hints
    if unused and unused.get("item"):
        context["Checked suggestion this task came from (untrusted leads to inspect, no write approval)"] = (
            leads(unused["item"]))
    return context


def schema_fields(task_id, cfg, part):
    report = (f"Write the complete Markdown specification here. Begin with # {task_id} and the title. "
              "Include a separate ## heading and body for each of these sections in order: "
              + ", ".join(HEADINGS) + ". A short summary is invalid.")
    notes = []
    if part:
        notes.append("For ready, match the request's two writer lists exactly. Every requested test file "
                     "needs coverage, including preserve refactors. Keep read-only evidence in paths.")
        if part.get("delete_files"):
            notes.append("Use preserve verification on a planned pipeline. Copy the Delete list exactly "
                         "into delete_files and keep those paths in implementation_files.")
        else:
            notes.append("Leave delete_files empty.")
    if choice := approval_points.gates(cfg):
        notes.append(f"Minimum verification: {choice.verification}. Minimum planning: {choice.planning}.")
        if choice.require_changelog:
            if part:
                notes.append("The project requires a changelog entry. List CHANGELOG.md only if it is in the "
                             "requested file list. The controller adds any automatically reserved entry.")
            else:
                notes.append("Include CHANGELOG.md in implementation_files.")
    if not notes:
        return report, REFINEMENT
    notes.append("If that scope cannot work, use needs_clarification.")
    return report, {**REFINEMENT, "description": " ".join(notes)}


def check_pin(part, detail):
    """Check the canonical scope before saving it, including on checkpoint replay."""
    if part and detail["outcome"] == "ready":
        require(not feature_plan.pinned_preserve(part) or detail.get("verification") == "preserve",
                "This part requires PRESERVE. Keep the same tests passing before and after the refactoring.",
                code="refinement_scope")
        require(feature_plan.scope_matches(part, detail),
                "Refined specification differs from the pinned file lists. For ready, use exactly "
                "the requested tests, implementation files and deletions. If that scope is "
                "insufficient use needs_clarification.", code="refinement_scope")


def use_pinned(flow, request, checkpoint):
    """Only a complete, checked proposal can replace the first refiner call. Approval is still ahead."""
    part = getattr(flow, "pinned_part", None)
    if not part or "specification" not in part:
        return False
    from ..features.pinned_specification import examine
    proposal = examine(flow, part, request, check_pin)
    if proposal is None:
        progress.say("[VERRUN] refine · pinned specification incomplete or invalid · asking the refiner")
        return False
    content, detail, requested = proposal
    flow.prepare()  # Recheck the source, policy and request immediately before saving the checkpoint.
    artifact = flow.artifact(f"history/pinned-refine-{sha(content.encode())}.md", content)
    pending = checkpoint(artifact, detail, requested)
    flow.data.setdefault("reused", []).append("pinned:refine")
    flow.data["pending_refinement"] = pending
    flow.state.move("REFINING", "Checked pinned feature specification")
    progress.say("[VERRUN] refine · validated pinned feature specification · no model call")
    flow.finish_refinement(pending)
    return True
