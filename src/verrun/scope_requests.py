"""A model can request a scope extension. Only the owner can authorize it."""
from copy import deepcopy

from . import scope_to_plan
from .call_budget import PENDING_IMPLEMENTATION
from .core import Blocked, json_sha, now, require, safe_path
from .intake import CHANGELOG, REFINEMENT, planned_instead, validate_refinement
from .rules import OWNER, SCOPE_REQUEST_SCHEMA, validate_result, validate_scope_request


class Requested(Blocked):
    def __init__(self, entries, updates):
        super().__init__("SCOPE_REQUIRED")
        self.entries = entries
        self.updates = updates


def extend_schema(definition):
    properties = definition["properties"]
    properties["scope_request"] = deepcopy(SCOPE_REQUEST_SCHEMA)
    properties["test_updates"] = deepcopy(REFINEMENT["properties"]["test_updates"])
    definition["required"].extend(("scope_request", "test_updates"))


def check(flow, payload, binding, stage):
    """Strip only the extension fields. A request cannot also deliver edits or a review."""
    entries = payload.pop("scope_request", [])
    updates = payload.pop("test_updates", [])
    require(isinstance(entries, list) and isinstance(updates, list), "Scope additions must be lists")
    entries = validate_scope_request(flow.cfg, entries, verdict=payload.get("verdict"),
                                     changes=payload.get("changes"), root=flow.root)
    if not entries:
        require(not updates, "test_updates outside refinement require SCOPE_REQUIRED")
        return
    require(stage != "refine", "Request complete scope during refinement")
    for key in ("plan_files", "learning_candidates", "findings", "previous_findings", "test_changes_required",
                "regressions_verified", "previous_findings_resolved"):
        require(not payload.pop(key, None), "A scope request must stand alone")
    validate_result(payload, binding, stage, (), scope_requested=True)
    raise Requested(entries, updates)


def combined(requests):
    """Simultaneous plan reviewers may ask for the same extra file."""
    entries, updates = {}, []
    for request in requests:
        for item in request.entries:
            previous = entries.setdefault(item["path"], item)
            require(previous["operation"] == item["operation"], "Conflicting scope requests for one path")
        for update in request.updates:
            if update not in updates:
                updates.append(update)
    return Requested(list(entries.values()), updates)


def changelog_entry():
    return {"path": CHANGELOG, "operation": "modify_file", "reason": "Automatically included for production changes"}


def proposed(flow, entries, updates):
    detail = deepcopy(flow.data["refinement"])
    approved = set(detail["implementation_files"] + detail["test_files"])
    expected = {item["path"] for item in entries if item["operation"] == "update_existing_test"}
    require(isinstance(updates, list) and all(isinstance(item, dict) and isinstance(item.get("path"), str)
                                              for item in updates)
            and expected == {item["path"] for item in updates},
            "Each update_existing_test needs the exact changes in test_updates")
    for item in entries:
        path, operation = item["path"], item["operation"]
        if operation == "read_context":
            require(path not in detail["paths"] and path not in approved, "Context already available")
            detail["paths"].append(path)
        else:
            if operation == "modify_file":
                require(safe_path(flow.root, path).is_file(), "Use create_file for a new file")
            if path in approved:
                require(operation == "update_existing_test", "File already in scope")
                continue
            key = "test_files" if flow.cfg["file_rules"].writable_test(path) else "implementation_files"
            detail[key].append(path)
    if updates:
        detail.setdefault("test_updates", []).extend(updates)
        # Existing lines need a plan and its reviews. Without such a route the check below refuses the request.
        detail["pipeline"] = planned_instead(flow.cfg, flow.task, detail) or detail["pipeline"]
    checked = validate_refinement(flow.root, flow.cfg, flow.task, detail, flow.spec_path.read_text())
    flow.required_test_classes(checked)
    # The same controller-owned addition as at initial refinement. No other implicit scope changes.
    if checked != detail:
        require(checked == {**detail, "implementation_files": [*detail["implementation_files"], CHANGELOG]},
                "The request must name every additional file")
        validate_scope_request(flow.cfg, [changelog_entry()], root=flow.root)
    for item in updates:
        flow.made_before_red(item)  # also validate explicit markers before showing the question
    return checked


def fingerprint(flow, request):
    data = flow.data
    return json_sha([flow.binding(diff=True), data["refinement"], data["approvals"], data.get("set_aside"),
                     data.get("resume_stage") if data["stage"] == "PAUSED" else data["stage"], request])


def verify(flow, pending):
    flow.prepare()
    request = pending["request"]
    require(pending["digest"] == fingerprint(flow, request), "Scope checkpoint changed")
    require(flow.has_approval("baseline") and
            ("plan" not in flow.data["approvals"] or flow.has_approval("plan")), "Stale approval before scope change")
    entries = validate_scope_request(flow.cfg, request["entries"], root=flow.root)
    detail = proposed(flow, entries, request["updates"])
    if detail["pipeline"] != flow.data["refinement"]["pipeline"]:
        scope_to_plan.proposal(flow, detail)  # a route the task cannot take is refused before the question
    return detail


def park(flow, error):
    request = {"entries": error.entries, "updates": error.updates}
    pending = {"request": request, "digest": fingerprint(flow, request)}
    verify(flow, pending)
    flow.data["pending_scope"] = pending
    flow.state.move("PAUSED", "SCOPE_REQUIRED · waiting for the owner's approval of additional scope")


def additions(flow, request, shown):
    lines = []
    if warning := flow.contract_migration_warning(shown):
        lines.append(warning + ".")
    for entry in request["entries"]:
        lines.append(f"  {entry['operation']}  {entry['path']}  ·  {entry['reason']}")
    for item in request["updates"]:
        phase = "before_red" if flow.made_before_red(item) else "before_green"
        lines.append(f"  {item['path']}  ·  {phase}  ·  {item['reason']}")
        for prefix, key in (("-", "before"), ("+", "after")):
            lines.extend(prefix + line for line in item[key].removesuffix("\n").split("\n"))
    return lines


def question(flow, request, shown):
    return "\n".join([f"\n{flow.task['id']} · Additional scope for the current plan and candidate",
                      *additions(flow, request, shown),
                      "Approve only these additions and keep the existing work? [y/N] "])


def resume_at(flow, request):
    """A later test addition still goes through its writer and the original proof obligations."""
    data = flow.data
    stage = data["resume_stage"]
    if stage == "PLAN_REVIEW":
        data["reviews"].pop(data["review_round"], None)
    writing = any(item["operation"] != "read_context" and item["path"] in flow.task["implementation_files"]
                  for item in request["entries"])
    if stage == "TEST_IMPLEMENTATION" and writing and data.get("correction_reason"):
        data[PENDING_IMPLEMENTATION] = {"reason": data["correction_reason"]}
    if stage not in {"IMPLEMENTATION", "FINAL_REVIEW"}:
        return stage
    data.pop("security_final_review", None)
    if all(item["operation"] == "read_context" for item in request["entries"]):
        return stage
    for path in data.pop("derived", None) or {}:
        data["edits"].pop(path, None)
    for key in ("verified_candidate", "final_review", "red_test_text", "red_tests"):
        data.pop(key, None)
    new_tests = any(item["path"] in flow.task["test_files"] and item["operation"] in {"create_file", "add_tests"}
                    for item in request["entries"])
    developer = stage == "IMPLEMENTATION" or writing
    if stage == "FINAL_REVIEW" and (writing or new_tests):
        data["correction_reason"] = "Apply the additional scope approved by the owner."
    # Renew RED under the expanded policy with only the test edits. The existing mixed
    # review path restores production and calls the developer only when still needed.
    if flow.red_route():
        production = {path: text for path, text in data["edits"].items() if path not in flow.task["test_files"]}
        if production or stage == "FINAL_REVIEW":
            data["set_aside"] = production
            for path in production:
                data["edits"].pop(path)
    if developer and ("set_aside" in data or new_tests and data.get("correction_reason")):
        data[PENDING_IMPLEMENTATION] = {"reason": data["correction_reason"]}
    if new_tests:
        return "TEST_IMPLEMENTATION"
    if flow.red_route():
        return "RED_VERIFICATION"
    return "IMPLEMENTATION" if developer else "GREEN_VERIFICATION"


def approve(flow, confirm):
    data = flow.data
    require(data["stage"] == "PAUSED", "Scope request is no longer pending")
    pending = deepcopy(data["pending_scope"])
    shown = verify(flow, pending)
    request = pending["request"]
    named = {item["path"] for item in request["entries"] if item["operation"] != "read_context"}
    added = set(shown["implementation_files"]) - set(data["refinement"]["implementation_files"])
    automatic = [changelog_entry()] if CHANGELOG in added - named else []
    listed = {**request, "entries": request["entries"] + automatic}
    replan = shown["pipeline"] != data["refinement"]["pipeline"]
    if replan:
        agreed = scope_to_plan.ask(flow, shown, additions(flow, listed, shown), pending, confirm)
    else:
        agreed = confirm(question(flow, listed, shown))
    if not agreed:
        return False
    require(pending == data.get("pending_scope"), "Scope request changed during confirmation")
    detail = verify(flow, pending)
    require(detail == shown, "Proposed scope changed during confirmation")
    if automatic:
        pending["automatic"] = automatic
    if replan:
        scope_to_plan.start(flow, detail, pending)
        return True
    if automatic:
        data["automatic_changelog"] = True
    old = data["approvals"]
    if any(item["operation"] != "read_context" for item in request["entries"]):
        flow.undo_test_updates()
    data["refinement"] = detail
    flow.configure_scope(detail)
    data["policy_hash"] = flow.policy_hash()  # includes the files and approved changes in flow.task
    data.setdefault("scope_extensions", []).append({**pending, "actor": OWNER, "at": now(), "previous": old})
    data["approvals"] = {kind: {"binding": flow.approval_value(kind), "at": now(), "actor": OWNER}
                         for kind in ("baseline", "plan") if kind in old}
    data["resume_stage"] = resume_at(flow, request)
    del data["pending_scope"]
    flow.write_context()
    flow.state.save()
    return True
